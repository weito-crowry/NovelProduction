# Tunnel diagnostics

The NovelProduction Tunnel executable is
`MCP\.tools\tunnel-client\tunnel-client.exe`. Its inspected version is
`0.0.9+62b9b42f698ec5319d2115e0c0ff1dcf6557d7ae`. `--version` and `run --help`
confirm `tunnel-client run --profile novel-production`; the help also supports
`--log.file` and `--log.format json`. Do not use the similarly named executable
from another checkout.

The existing `novel-production` profile was not opened or changed. Keep the
existing direct command available:

```powershell
$tunnelClient = Join-Path $PWD "MCP\.tools\tunnel-client\tunnel-client.exe"
& $tunnelClient run --profile novel-production
```

## Optional safe wrapper

The wrapper keeps a sanitized lifecycle JSONL separate from the child's
stdout/stderr. It launches the same binary and profile with `shell=False`:

```powershell
$tunnelClient = Join-Path $PWD "MCP\.tools\tunnel-client\tunnel-client.exe"
$logDir = Join-Path $env:LOCALAPPDATA "NovelProduction\logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$nativeLog = Join-Path $logDir "tunnel-client-novel-production.jsonl"
uv run --directory MCP python -m novel_mcp.tunnel_diagnostics `
    --profile novel-production `
    --executable $tunnelClient `
    --client-log-file $nativeLog
```

`--client-log-file` passes `--log.file <path> --log.format json` to the
installed v0.0.9 client. Do not set `--log.http-raw-unsafe`: its help says that
option logs full raw HTTP requests and responses, including bodies and headers.
The native client log is separate from the wrapper's sanitized file. Its event
redaction has not been independently verified; protect it as operational data
and do not commit it. To keep only the wrapper's sanitized lifecycle events,
omit `--client-log-file`.

Ctrl+C reaches the child normally. If it remains alive, the wrapper waits five
seconds, then terminates and, if necessary, kills only the child it started. It
does not stop any pre-existing API, MCP, Tunnel, or database process.

## Log locations and what they show

The wrapper writes `tunnel-<wrapper-pid>-<instance>.jsonl` under
`%LOCALAPPDATA%\NovelProduction\logs` or `NOVEL_LOG_DIR`. It uses the shared
logging settings, 10 MiB rotation with five backups, 14-day/20-completed-group
retention, and hourly pruning. `pid` and `wrapper_pid` identify the wrapper;
`child_pid` identifies the client. The wrapper records only fixed lifecycle
events (`tunnel_start`, `tunnel_child_start`, `heartbeat`, `tunnel_exit`), exit
code, uptime, discarded stdout/stderr byte counts, and child metrics when
available. Raw child stdout/stderr is drained on separate threads and is never
written to this file. Unavailable child metrics are `null`.

The inspected help did not establish stable connection/reconnect event text.
The wrapper therefore does not classify child output as connected or
disconnected. Its `tunnel_start` means only that the child was launched. The
wrapper does not observe the child's MCP descendant state. The native JSON log
may provide additional client detail, but those fields have not been validated
against a live connection.

## Capture before a restart

Preserve the newest logs before restarting a component. Do not include profile
contents, credentials, or native log files in a commit.

```powershell
$logDir = Join-Path $env:LOCALAPPDATA "NovelProduction\logs"
$apiLog = Get-ChildItem $logDir -Filter "api-*.jsonl*" -File |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
$mcpLog = Get-ChildItem $logDir -Filter "mcp-*.jsonl*" -File |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
$tunnelLog = Get-ChildItem $logDir -Filter "tunnel-*.jsonl*" -File |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
Get-Content -LiteralPath $apiLog.FullName -Tail 100
Get-Content -LiteralPath $mcpLog.FullName -Tail 100
Get-Content -LiteralPath $tunnelLog.FullName -Tail 100
Invoke-RestMethod http://127.0.0.1:8765/api/v1/health
```

To correlate one known trace without dumping whole files:

```powershell
$traceId = "<trace-id-from-the-failed-call>"
foreach ($file in @($mcpLog, $apiLog)) {
    Get-Content -LiteralPath $file.FullName | ForEach-Object {
        try { $_ | ConvertFrom-Json } catch { $null }
    } | Where-Object { $_.trace_id -eq $traceId } |
        Select-Object timestamp, component, event, trace_id, status, result
}
```

Use PIDs and heartbeat times to distinguish layers: API heartbeat/health
without a matching `tool_start` points before MCP dispatch; `tool_start` without
`http_start` points within MCP dispatch; `http_start` plus API
`request_start`/`request_end` identifies the HTTP/API path. A Tunnel heartbeat
proves only that the wrapper observed its child process. It does not prove
remote connectivity.

## L2C isolated dogfood evidence

Record the isolated stdio initialize/list/call result, read/write totals and
latency summary, failure-injection result, matched safe trace IDs, final
inflight count, and API/MCP heartbeat resource fields here after running the
L2C procedure. Live Tunnel connection testing is separate and must be reported
as `NOT_RUN` when it would compete with the active connection.
