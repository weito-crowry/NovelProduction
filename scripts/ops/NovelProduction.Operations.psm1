Set-StrictMode -Version 2.0

function Invoke-NovelProductionStop {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][scriptblock]$StopTunnel,
        [Parameter(Mandatory = $true)][scriptblock]$StopApi
    )

    try {
        $tunnelStopped = [bool](& $StopTunnel)
    } catch {
        $exceptionType = $_.Exception.GetType().Name
        throw "Tunnel stop failed; API stop was not attempted (Exception=$exceptionType)."
    }
    try {
        $apiStopped = [bool](& $StopApi)
    } catch {
        $exceptionType = $_.Exception.GetType().Name
        throw "API stop failed; no later lifecycle actions were attempted (Exception=$exceptionType)."
    }
    return [pscustomobject]@{
        TunnelStopped = $tunnelStopped
        ApiStopped = $apiStopped
    }
}

function Invoke-NovelProductionStart {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][scriptblock]$StartApi,
        [Parameter(Mandatory = $true)][scriptblock]$StartTunnel,
        [switch]$ApiOnly
    )

    try {
        $null = & $StartApi
    } catch {
        $exceptionType = $_.Exception.GetType().Name
        throw "API start failed; Tunnel start was not attempted (Exception=$exceptionType)."
    }
    $tunnelStarted = $false
    if (-not $ApiOnly) {
        try {
            $null = & $StartTunnel
        } catch {
            $exceptionType = $_.Exception.GetType().Name
            throw "Tunnel start failed after API start; API remains running (Exception=$exceptionType)."
        }
        $tunnelStarted = $true
    }
    return [pscustomobject]@{
        ApiStarted = $true
        TunnelStarted = $tunnelStarted
        ApiOnly = [bool]$ApiOnly
    }
}

function Invoke-NovelProductionRestart {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][scriptblock]$Preflight,
        [Parameter(Mandatory = $true)][scriptblock]$StopTunnel,
        [Parameter(Mandatory = $true)][scriptblock]$StopApi,
        [Parameter(Mandatory = $true)][scriptblock]$StartApi,
        [Parameter(Mandatory = $true)][scriptblock]$StartTunnel,
        [Parameter(Mandatory = $true)][scriptblock]$TestTunnelActive,
        [switch]$ApiOnly
    )

    if ($ApiOnly) {
        try {
            $tunnelActive = [bool](& $TestTunnelActive)
        } catch {
            $failureCode = [string]$_.Exception.Message
            if ($failureCode -notmatch '^tunnel_listener_query_[A-Za-z0-9_.-]{1,64}$') {
                $failureCode = $_.Exception.GetType().Name
            }
            throw "ApiOnly Restart Tunnel activity check failed; no process or state changes were made (cause=$failureCode)."
        }
        if ($tunnelActive) {
            throw "ApiOnly Restart refused because Tunnel appears active. No processes were changed; use a full Restart to restart the pair."
        }
    }

    try {
        $null = & $Preflight
    } catch {
        $failureCode = [string]$_.Exception.Message
        if ($failureCode -notmatch '^(?:restart_preflight|profile_inventory|profile_inspection)_[A-Za-z0-9_.-]{1,64}$') {
            $failureCode = $_.Exception.GetType().Name
        }
        throw "Restart preflight failed (cause=$failureCode); no process or state changes were made."
    }

    $stopResult = Invoke-NovelProductionStop -StopTunnel $StopTunnel -StopApi $StopApi
    $startResult = Invoke-NovelProductionStart -StartApi $StartApi -StartTunnel $StartTunnel -ApiOnly:$ApiOnly
    return [pscustomobject]@{
        TunnelStopped = $stopResult.TunnelStopped
        ApiStopped = $stopResult.ApiStopped
        ApiStarted = $startResult.ApiStarted
        TunnelStarted = $startResult.TunnelStarted
        ApiOnly = $startResult.ApiOnly
    }
}

function Resolve-NovelProductionListenerSnapshot {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][ValidateRange(1, 65535)][int]$Port,
        [Parameter(Mandatory = $true)][scriptblock]$Query
    )

    try {
        $connections = @(& $Query)
    } catch {
        $errorId = [string]$_.FullyQualifiedErrorId
        if ($errorId -match '^CmdletizationQuery_NotFound,Get-NetTCPConnection(?:,|$)') {
            return [pscustomobject]@{
                Outcome = "ok"
                PortState = "free"
                Listeners = @()
                FailureType = ""
            }
        }
        $failureType = $_.Exception.GetType().Name
        if ($failureType -notmatch '^[A-Za-z][A-Za-z0-9_.]{0,79}$') { $failureType = "Unknown" }
        return [pscustomobject]@{
            Outcome = "unavailable"
            PortState = "unknown"
            Listeners = @()
            FailureType = $failureType
        }
    }

    $listeners = @($connections | Where-Object {
        $null -ne $_ -and $null -ne $_.LocalPort -and [int]$_.LocalPort -eq $Port
    })
    $portState = if ($listeners.Count -gt 0) { "occupied" } else { "free" }
    return [pscustomobject]@{
        Outcome = "ok"
        PortState = $portState
        Listeners = $listeners
        FailureType = ""
    }
}

function Resolve-NovelProductionListenerOwner {
    [CmdletBinding()]
    param(
        [int[]]$ListenerOwnerIds = @(),
        [Parameter(Mandatory = $true)][ValidateRange(1, 2147483647)][int]$ManagedRootId,
        [Parameter(Mandatory = $true)][hashtable]$ProcessParents
    )

    if ($ListenerOwnerIds.Count -eq 0) { return "free" }
    foreach ($listenerOwnerId in $ListenerOwnerIds) {
        $cursor = [int]$listenerOwnerId
        $visited = New-Object 'System.Collections.Generic.HashSet[int]'
        $foundManagedRoot = $false
        for ($depth = 0; $depth -lt 64; $depth++) {
            if ($cursor -eq $ManagedRootId) {
                $foundManagedRoot = $true
                break
            }
            if ($cursor -le 0 -or -not $visited.Add($cursor) -or -not $ProcessParents.ContainsKey($cursor)) {
                break
            }
            $parentId = [int]$ProcessParents[$cursor]
            if ($parentId -le 0) { break }
            $cursor = $parentId
        }
        if (-not $foundManagedRoot) { return "other" }
    }
    return "managed"
}

function ConvertTo-NovelProductionWindowsArgument {
    param([AllowEmptyString()][string]$Argument)

    $builder = New-Object System.Text.StringBuilder
    [void]$builder.Append([char]34)
    $backslashes = 0
    foreach ($character in $Argument.ToCharArray()) {
        if ($character -eq [char]92) {
            $backslashes++
            continue
        }
        if ($character -eq [char]34) {
            if ($backslashes -gt 0) {
                [void]$builder.Append([char]92, ($backslashes * 2))
            }
            [void]$builder.Append([char]92)
            [void]$builder.Append([char]34)
        } else {
            if ($backslashes -gt 0) {
                [void]$builder.Append([char]92, $backslashes)
            }
            [void]$builder.Append($character)
        }
        $backslashes = 0
    }
    if ($backslashes -gt 0) {
        [void]$builder.Append([char]92, ($backslashes * 2))
    }
    [void]$builder.Append([char]34)
    return $builder.ToString()
}

function Stop-NovelProductionProcessTree {
    param([Parameter(Mandatory = $true)][System.Diagnostics.Process]$Process)

    if ($Process.HasExited) { return }
    $taskkill = Join-Path $env:SystemRoot "System32\taskkill.exe"
    if (Test-Path -LiteralPath $taskkill -PathType Leaf) {
        $killer = New-Object System.Diagnostics.Process
        try {
            $killerInfo = New-Object System.Diagnostics.ProcessStartInfo
            $killerInfo.FileName = $taskkill
            $killerInfo.Arguments = "/PID $($Process.Id) /T /F"
            $killerInfo.UseShellExecute = $false
            $killerInfo.CreateNoWindow = $true
            $killerInfo.RedirectStandardOutput = $true
            $killerInfo.RedirectStandardError = $true
            $killer.StartInfo = $killerInfo
            if ($killer.Start()) {
                $outTask = $killer.StandardOutput.ReadToEndAsync()
                $errTask = $killer.StandardError.ReadToEndAsync()
                if (-not $killer.WaitForExit(3000)) {
                    try { $killer.Kill() } catch { }
                }
                $null = $outTask
                $null = $errTask
            }
        } catch {
        } finally {
            $killer.Dispose()
        }
    }

    if (-not $Process.HasExited) {
        try { $Process.Kill() } catch { }
        $null = $Process.WaitForExit(2000)
    }
}

function Invoke-NovelProductionBoundedProcess {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @(),
        [Parameter(Mandatory = $true)][ValidateRange(0.1, 60)][double]$TimeoutSeconds,
        [string]$WorkingDirectory
    )

    $process = $null
    try {
        if (-not (Test-Path -LiteralPath $FilePath -PathType Leaf)) {
            return [pscustomobject]@{
                Outcome = "unavailable"
                ExitCode = $null
                StandardOutput = ""
                StandardErrorType = ""
                ExceptionType = "FileNotFoundException"
                ProcessId = $null
            }
        }

        $quotedArguments = @($Arguments | ForEach-Object {
            ConvertTo-NovelProductionWindowsArgument -Argument ([string]$_)
        })
        $startInfo = New-Object System.Diagnostics.ProcessStartInfo
        $startInfo.FileName = $FilePath
        $startInfo.Arguments = $quotedArguments -join " "
        $startInfo.UseShellExecute = $false
        $startInfo.CreateNoWindow = $true
        $startInfo.RedirectStandardOutput = $true
        $startInfo.RedirectStandardError = $true
        if (-not [string]::IsNullOrWhiteSpace($WorkingDirectory)) {
            $startInfo.WorkingDirectory = $WorkingDirectory
        }

        $process = New-Object System.Diagnostics.Process
        $process.StartInfo = $startInfo
        if (-not $process.Start()) {
            return [pscustomobject]@{
                Outcome = "unavailable"
                ExitCode = $null
                StandardOutput = ""
                StandardErrorType = ""
                ExceptionType = "ProcessStartFailed"
                ProcessId = $null
            }
        }

        $processId = $process.Id
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        $waitMilliseconds = [int][Math]::Ceiling($TimeoutSeconds * 1000)
        if (-not $process.WaitForExit($waitMilliseconds)) {
            Stop-NovelProductionProcessTree -Process $process
            return [pscustomobject]@{
                Outcome = "timeout"
                ExitCode = $null
                StandardOutput = ""
                StandardErrorType = ""
                ExceptionType = ""
                ProcessId = $processId
            }
        }

        $process.WaitForExit()
        $stdout = $stdoutTask.GetAwaiter().GetResult()
        $stderr = $stderrTask.GetAwaiter().GetResult()
        $standardErrorType = ""
        if ($process.ExitCode -ne 0) {
            $standardErrorType = "NonZeroExit"
            foreach ($line in @($stderr -split "`r?`n")) {
                if ($line -match '^\s*(?<type>[A-Za-z_][A-Za-z0-9_.]{0,80}(?:Error|Exception))\s*:') {
                    $standardErrorType = $Matches.type
                }
            }
        }
        if ($stdout.Length -gt 1048576) {
            return [pscustomobject]@{
                Outcome = "unavailable"
                ExitCode = $process.ExitCode
                StandardOutput = ""
                StandardErrorType = $standardErrorType
                ExceptionType = "OutputLimitExceeded"
                ProcessId = $processId
            }
        }
        return [pscustomobject]@{
            Outcome = $(if ($process.ExitCode -eq 0) { "ok" } else { "failed" })
            ExitCode = $process.ExitCode
            StandardOutput = $stdout
            StandardErrorType = $standardErrorType
            ExceptionType = ""
            ProcessId = $processId
        }
    } catch {
        return [pscustomobject]@{
            Outcome = "unavailable"
            ExitCode = $null
            StandardOutput = ""
            StandardErrorType = ""
            ExceptionType = $_.Exception.GetType().Name
            ProcessId = $(if ($process) { $process.Id } else { $null })
        }
    } finally {
        if ($process) { $process.Dispose() }
    }
}

function New-NovelProductionStatusCheck {
    param([string]$Name, [string]$Status, [string]$Detail)
    return [pscustomobject]@{ Name = $Name; Status = $Status; Detail = $Detail }
}

function Get-NovelProductionSafeToken {
    param([object]$Value, [switch]$AllowInteger)

    if ($AllowInteger -and $Value -is [int]) { return $Value }
    if ($Value -is [string] -and $Value -match '^[A-Za-z0-9_.:-]{1,64}$') {
        return $Value
    }
    return $null
}

function Resolve-NovelProductionStatus {
    [CmdletBinding()]
    param([Parameter(Mandatory = $true)][object]$Observation)

    $checks = New-Object 'System.Collections.Generic.List[object]'
    $diagnosticUnavailable = $false
    $apiState = [string]$Observation.ApiProcess
    $tunnelState = [string]$Observation.TunnelProcess
    $apiPortOwner = [string]$Observation.ApiPortOwner
    $tunnelPortOwner = [string]$Observation.TunnelPortOwner
    $tunnelActive = $tunnelState -eq "managed"
    $apiActive = $apiState -eq "managed"

    switch ($apiState) {
        "managed" { $checks.Add((New-NovelProductionStatusCheck "API_PROCESS" "PASS" "managed process identity matches")) }
        "stopped" { $checks.Add((New-NovelProductionStatusCheck "API_PROCESS" "SKIP" "no managed API process")) }
        "unavailable" { $checks.Add((New-NovelProductionStatusCheck "API_PROCESS" "INFO" "process identity could not be inspected")); $diagnosticUnavailable = $true }
        default { $checks.Add((New-NovelProductionStatusCheck "API_PROCESS" "FAIL" "process identity mismatch or unknown state")) }
    }

    $apiHealth = $Observation.ApiHealth
    $apiHealthStatus = "SKIP"
    $apiHealthDetail = "API is stopped"
    $apiHealthOutcome = [string]$apiHealth.Outcome
    if ($apiHealthOutcome -eq "ok" -and [int]$apiHealth.HttpStatusCode -eq 200 -and [string]$apiHealth.ResponseStatus -eq "ok") {
        $apiHealthStatus = "PASS"
        $apiHealthDetail = "HTTP=200 response=ok"
    } elseif ($apiHealthOutcome -eq "failed") {
        if ($apiActive -or $apiPortOwner -ne "free") {
            $apiHealthStatus = "FAIL"
            $httpText = if ([int]$apiHealth.HttpStatusCode -gt 0) { "HTTP=$([int]$apiHealth.HttpStatusCode)" } else { "HTTP=unavailable" }
            $exceptionType = Get-NovelProductionSafeToken $apiHealth.ExceptionType
            $apiHealthDetail = $httpText
            if ($exceptionType) { $apiHealthDetail += " exception=$exceptionType" }
        }
    } elseif ($apiHealthOutcome -eq "unavailable") {
        $apiHealthStatus = "INFO"
        $apiHealthDetail = "API health request could not be completed"
        if ($apiActive) { $diagnosticUnavailable = $true }
    } elseif ($apiHealthOutcome -eq "skip") {
        if ($apiActive) {
            $apiHealthStatus = "INFO"
            $apiHealthDetail = "API health request was not run"
            $diagnosticUnavailable = $true
        }
    }
    $checks.Add((New-NovelProductionStatusCheck "API_HEALTH" $apiHealthStatus $apiHealthDetail))

    $apiPortStatus = "FAIL"
    $apiPortDetail = "port owner is unknown"
    switch ($apiPortOwner) {
        "managed" {
            if ($apiActive) {
                $apiPortStatus = "PASS"
                $apiPortDetail = "occupied by managed API; expected while API is running"
            } else {
                $apiPortDetail = "occupied without a matching managed API process"
            }
        }
        "free" {
            if ($apiActive) {
                $apiPortDetail = "free while the managed API process is active"
            } else {
                $apiPortStatus = "SKIP"
                $apiPortDetail = "free while API is stopped"
            }
        }
        "other" { $apiPortDetail = "occupied by an untracked or unrelated process; left untouched" }
        "unavailable" { $apiPortStatus = "INFO"; $apiPortDetail = "listener owner could not be inspected"; $diagnosticUnavailable = $true }
    }
    $checks.Add((New-NovelProductionStatusCheck "API_PORT" $apiPortStatus $apiPortDetail))

    switch ($tunnelState) {
        "managed" { $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PROCESS" "PASS" "managed Tunnel process identity matches")) }
        "stopped" { $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PROCESS" "SKIP" "no managed Tunnel process")) }
        "unavailable" { $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PROCESS" "INFO" "process identity could not be inspected")); if ($tunnelActive) { $diagnosticUnavailable = $true } }
        default { $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PROCESS" "FAIL" "process identity mismatch or unknown state")) }
    }

    $tunnelPortStatus = "FAIL"
    $tunnelPortDetail = "port owner is unknown"
    switch ($tunnelPortOwner) {
        "managed" {
            if ($tunnelActive) {
                $tunnelPortStatus = "PASS"
                $tunnelPortDetail = "occupied by managed Tunnel; expected while Tunnel is running"
            } else {
                $tunnelPortDetail = "occupied without a matching managed Tunnel process"
            }
        }
        "free" {
            if ($tunnelActive) {
                $tunnelPortDetail = "free while the managed Tunnel process is active"
            } else {
                $tunnelPortStatus = "SKIP"
                $tunnelPortDetail = "free while Tunnel is stopped"
            }
        }
        "other" { $tunnelPortDetail = "occupied by an untracked or unrelated process; left untouched" }
        "unavailable" { $tunnelPortStatus = "INFO"; $tunnelPortDetail = "listener owner could not be inspected"; if ($tunnelActive) { $diagnosticUnavailable = $true } }
    }
    $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PORT" $tunnelPortStatus $tunnelPortDetail))

    if ($null -eq $Observation.ProfileImported) {
        $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PROFILE_IMPORTED" "INFO" "profile inventory could not be inspected"))
        if ($tunnelActive) { $diagnosticUnavailable = $true }
    } elseif ([bool]$Observation.ProfileImported) {
        $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PROFILE_IMPORTED" "PASS" "configured profile is imported"))
    } elseif ($tunnelActive) {
        $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PROFILE_IMPORTED" "FAIL" "active Tunnel profile is not present in inventory"))
    } else {
        $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PROFILE_IMPORTED" "INFO" "profile is not imported; Tunnel is not running"))
    }

    $profile = $Observation.ProfileInspection
    $profileOutcome = [string]$profile.Outcome
    if ($profileOutcome -eq "ok" -and [bool]$profile.ExecutionValid) {
        $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PROFILE_EXECUTION" "PASS" "MCP command, API URL, runtime, and loopback health address match"))
    } elseif ($profileOutcome -eq "ok" -or $profileOutcome -eq "invalid") {
        $profileStatus = if ($tunnelActive) { "FAIL" } else { "INFO" }
        $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PROFILE_EXECUTION" $profileStatus "profile execution configuration does not match the local runtime"))
    } elseif ($profileOutcome -eq "unavailable" -and $tunnelActive) {
        $failurePhase = Get-NovelProductionSafeToken $profile.FailurePhase
        $failureCode = Get-NovelProductionSafeToken $profile.FailureCode
        $detail = "profile execution configuration could not be inspected"
        if ($failurePhase) { $detail += " phase=$failurePhase" }
        if ($failureCode) { $detail += " cause=$failureCode" }
        $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PROFILE_EXECUTION" "INFO" $detail))
        $diagnosticUnavailable = $true
    } else {
        $checks.Add((New-NovelProductionStatusCheck "TUNNEL_PROFILE_EXECUTION" "SKIP" "profile execution inspection was not needed"))
    }

    $credentialMode = Get-NovelProductionSafeToken $profile.CredentialMode
    if (-not $credentialMode) { $credentialMode = "unknown" }
    if ($profileOutcome -eq "ok" -and [bool]$profile.CredentialAvailable) {
        $checks.Add((New-NovelProductionStatusCheck "TUNNEL_CREDENTIAL_REF" "PASS" "mode=$credentialMode ref=available; value hidden"))
    } elseif ($profileOutcome -eq "ok" -or $profileOutcome -eq "invalid") {
        $credentialStatus = if ($tunnelActive) { "FAIL" } else { "INFO" }
        $checks.Add((New-NovelProductionStatusCheck "TUNNEL_CREDENTIAL_REF" $credentialStatus "mode=$credentialMode ref=unavailable; value hidden"))
    } elseif ($profileOutcome -eq "unavailable" -and $tunnelActive) {
        $failurePhase = Get-NovelProductionSafeToken $profile.FailurePhase
        $failureCode = Get-NovelProductionSafeToken $profile.FailureCode
        $detail = "credential reference availability could not be inspected"
        if ($failurePhase) { $detail += " phase=$failurePhase" }
        if ($failureCode) { $detail += " cause=$failureCode" }
        $checks.Add((New-NovelProductionStatusCheck "TUNNEL_CREDENTIAL_REF" "INFO" $detail))
        $diagnosticUnavailable = $true
    } else {
        $checks.Add((New-NovelProductionStatusCheck "TUNNEL_CREDENTIAL_REF" "SKIP" "credential reference inspection was not needed"))
    }

    foreach ($healthSpec in @(
        @{ Name = "TUNNEL_HEALTHZ"; Value = $Observation.TunnelHealthz },
        @{ Name = "TUNNEL_READYZ"; Value = $Observation.TunnelReadyz }
    )) {
        $probe = $healthSpec.Value
        $probeOutcome = [string]$probe.Outcome
        if (-not $tunnelActive) {
            $checks.Add((New-NovelProductionStatusCheck $healthSpec.Name "SKIP" "Tunnel is stopped"))
        } elseif ($probeOutcome -eq "ok" -and [int]$probe.HttpStatusCode -ge 200 -and [int]$probe.HttpStatusCode -lt 300) {
            $checks.Add((New-NovelProductionStatusCheck $healthSpec.Name "PASS" "HTTP=$([int]$probe.HttpStatusCode)"))
        } elseif ($probeOutcome -eq "failed") {
            $statusCode = if ([int]$probe.HttpStatusCode -gt 0) { [string]$probe.HttpStatusCode } else { "unavailable" }
            $checks.Add((New-NovelProductionStatusCheck $healthSpec.Name "FAIL" "HTTP=$statusCode"))
        } else {
            $checks.Add((New-NovelProductionStatusCheck $healthSpec.Name "INFO" "HTTP check could not be completed"))
            $diagnosticUnavailable = $true
        }
    }

    $mcp = $Observation.McpProbe
    $mcpOutcome = [string]$mcp.Outcome
    $apiHealthPassed = $apiHealthStatus -eq "PASS"
    if (-not $apiHealthPassed) {
        $checks.Add((New-NovelProductionStatusCheck "LOCAL_MCP_STDIO" "SKIP" "API health did not pass; separate stdio child was not started"))
    } elseif ($mcpOutcome -eq "ok") {
        $checks.Add((New-NovelProductionStatusCheck "LOCAL_MCP_STDIO" "PASS" "separate local child completed initialize, tools/list, and read-only project_list"))
    } elseif ($mcpOutcome -eq "unavailable" -or $mcpOutcome -eq "skip") {
        $exceptionType = Get-NovelProductionSafeToken $mcp.ExceptionType
        $detail = "separate local stdio probe could not be completed"
        if ($exceptionType) { $detail += " exception=$exceptionType" }
        $checks.Add((New-NovelProductionStatusCheck "LOCAL_MCP_STDIO" "INFO" $detail))
        $diagnosticUnavailable = $true
    } else {
        $phase = Get-NovelProductionSafeToken $mcp.Phase
        $errorCode = Get-NovelProductionSafeToken $mcp.ErrorCode -AllowInteger
        $detail = "outcome=$mcpOutcome"
        if ($phase) { $detail += " phase=$phase" }
        if ($errorCode -ne $null) { $detail += " error_code=$errorCode" }
        $exceptionType = Get-NovelProductionSafeToken $mcp.ExceptionType
        if ($exceptionType) { $detail += " exception=$exceptionType" }
        $checks.Add((New-NovelProductionStatusCheck "LOCAL_MCP_STDIO" "FAIL" $detail))
    }

    $externalDetail = "NOT_CHECKED; local status does not verify an existing Tunnel session or ChatGPT"
    $checks.Add((New-NovelProductionStatusCheck "EXTERNAL_CONNECTIVITY" "INFO" $externalDetail))
    $logPath = [string]$Observation.LogPath
    if (-not [string]::IsNullOrWhiteSpace($logPath)) {
        $checks.Add((New-NovelProductionStatusCheck "LOG_PATH" "INFO" $logPath))
    } else {
        $checks.Add((New-NovelProductionStatusCheck "LOG_PATH" "INFO" "configured log directory is unavailable"))
    }

    $failedChecks = @($checks | Where-Object { $_.Status -eq "FAIL" })
    $apiGood = $apiActive -and $apiHealthStatus -eq "PASS" -and $apiPortStatus -eq "PASS" `
        -and $mcpOutcome -eq "ok"
    $tunnelGood = $tunnelActive -and $tunnelPortStatus -eq "PASS" `
        -and [bool]$Observation.ProfileImported -and $profileOutcome -eq "ok" `
        -and [bool]$profile.ExecutionValid -and [bool]$profile.CredentialAvailable `
        -and [string]$Observation.TunnelHealthz.Outcome -eq "ok" `
        -and [string]$Observation.TunnelReadyz.Outcome -eq "ok"

    if ($failedChecks.Count -gt 0) {
        $overall = "DEGRADED"
        $exitCode = 1
    } elseif ($diagnosticUnavailable) {
        $overall = "DIAGNOSTIC_UNAVAILABLE"
        $exitCode = 2
    } elseif (-not $apiActive -and -not $tunnelActive -and $apiPortOwner -eq "free" -and $tunnelPortOwner -eq "free") {
        $overall = "STOPPED"
        $exitCode = 0
    } elseif ($apiGood -and -not $tunnelActive -and $tunnelPortOwner -eq "free") {
        $overall = "API_ONLY"
        $exitCode = 0
    } elseif ($apiGood -and $tunnelGood) {
        $overall = "LOCAL_HEALTHY"
        $exitCode = 0
    } else {
        $overall = "DEGRADED"
        $exitCode = 1
    }

    $legacy = [pscustomobject]@{
        ApiProcess = $apiActive
        ApiHealth = $apiHealthPassed
        ApiPortFree = ($apiPortOwner -eq "free")
        TunnelProfileImported = [bool]$Observation.ProfileImported
        TunnelProcess = $tunnelActive
        TunnelHealthz = ([string]$Observation.TunnelHealthz.Outcome -eq "ok")
        TunnelReadyz = ([string]$Observation.TunnelReadyz.Outcome -eq "ok")
    }
    return [pscustomobject]@{
        OverallState = $overall
        ExitCode = $exitCode
        ExternalConnectivity = "NOT_CHECKED"
        LogPath = $logPath
        Checks = @($checks.ToArray())
        Legacy = $legacy
    }
}

function Format-NovelProductionStatus {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][object]$Report,
        [ValidateSet("Human", "MachineReadable", "Legacy")][string]$Format = "Human"
    )

    if ($Format -eq "MachineReadable") {
        $safeChecks = @($Report.Checks | ForEach-Object {
            [ordered]@{ name = $_.Name; status = $_.Status; detail = $_.Detail }
        })
        $payload = [ordered]@{
            overall_state = $Report.OverallState
            exit_code = $Report.ExitCode
            external_connectivity = "NOT_CHECKED"
            log_path = $Report.LogPath
            checks = $safeChecks
        }
        return ($payload | ConvertTo-Json -Depth 6 -Compress)
    }

    if ($Format -eq "Legacy") {
        return @(
            "API_PROCESS=$($Report.Legacy.ApiProcess) API_HEALTH=$($Report.Legacy.ApiHealth) API_PORT_FREE=$($Report.Legacy.ApiPortFree)",
            "TUNNEL_PROFILE_IMPORTED=$($Report.Legacy.TunnelProfileImported) TUNNEL_PROCESS=$($Report.Legacy.TunnelProcess) TUNNEL_HEALTHZ=$($Report.Legacy.TunnelHealthz) TUNNEL_READYZ=$($Report.Legacy.TunnelReadyz)"
        )
    }

    $lines = @($Report.Checks | ForEach-Object {
        "[$($_.Status)] $($_.Name) :: $($_.Detail)"
    })
    $lines += "STATE=$($Report.OverallState) EXIT_CODE=$($Report.ExitCode)"
    return $lines
}

function Write-NovelProductionStatus {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][object]$Report,
        [ValidateSet("Human", "MachineReadable", "Legacy")][string]$Format = "Human"
    )

    $lines = @(Format-NovelProductionStatus -Report $Report -Format $Format)
    if ($Format -ne "Human") {
        foreach ($line in $lines) { Write-Output $line }
        return
    }

    foreach ($line in $lines) {
        $color = "Gray"
        if ($line -match '^\[PASS\]') { $color = "Green" }
        elseif ($line -match '^\[FAIL\]') { $color = "Red" }
        elseif ($line -match '^\[SKIP\]') { $color = "DarkGray" }
        elseif ($line -match '^\[INFO\]') { $color = "Cyan" }
        try {
            Write-Host $line -ForegroundColor $color
        } catch {
            Write-Output $line
        }
    }
}

Export-ModuleMember -Function @(
    "Invoke-NovelProductionStop",
    "Invoke-NovelProductionStart",
    "Invoke-NovelProductionRestart",
    "Resolve-NovelProductionListenerOwner",
    "Resolve-NovelProductionListenerSnapshot",
    "Invoke-NovelProductionBoundedProcess",
    "Resolve-NovelProductionStatus",
    "Format-NovelProductionStatus",
    "Write-NovelProductionStatus"
)
