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
uv run --python 3.14 --directory MCP python -m novel_mcp.tunnel_diagnostics `
    --profile novel-production `
    --executable $tunnelClient
```

The default example records only the wrapper's sanitized lifecycle events.
The wrapper's Python selection does not propagate to Tunnel's child MCP
process. In the existing profile, configure MCP startup as
`uv run --python 3.14 python -m novel_mcp.mcp_server`; keep its existing cwd
and arguments unchanged.

### Optional client-native JSON log

The existing `--client-log-file` option is an explicit opt-in. It passes
`--log.file <path> --log.format json` to the installed v0.0.9 client. The native
client log's redaction has not been verified. It is outside the wrapper's
sanitization and is not covered by any non-recording guarantee or size/retention
limit; choose a restricted location and manage its size and deletion separately.
Never set `--log.http-raw-unsafe`:
the client's help says that option writes full HTTP requests and responses,
including bodies and headers. Do not commit native client logs.

```powershell
$nativeLog = Join-Path $logDir "tunnel-client-novel-production.jsonl"
uv run --python 3.14 --directory MCP python -m novel_mcp.tunnel_diagnostics `
    --profile novel-production `
    --executable $tunnelClient `
    --client-log-file $nativeLog
```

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

For a short pre-restart capture, retain the tail of the active logs, parse the
JSON lines, then filter by trace. Avoid opening or copying profile files and
avoid collecting native Tunnel HTTP logs unless they have been separately
reviewed for redaction:

```powershell
Get-Content -LiteralPath $mcpLog.FullName -Tail 200
Get-Content -LiteralPath $apiLog.FullName -Tail 200
$mcpRows = Get-Content -LiteralPath $mcpLog.FullName |
    ForEach-Object { try { $_ | ConvertFrom-Json } catch { $null } }
$apiRows = Get-Content -LiteralPath $apiLog.FullName |
    ForEach-Object { try { $_ | ConvertFrom-Json } catch { $null } }
$mcpRows | Where-Object { $_.trace_id -eq $traceId } |
    Select-Object timestamp, component, event, trace_id, tool, method,
        status, result, error_code, exception_type
$apiRows | Where-Object { $_.trace_id -eq $traceId } |
    Select-Object timestamp, component, event, trace_id, method, route, status
Invoke-RestMethod http://127.0.0.1:8765/api/v1/health
```

Use PIDs and heartbeat times to distinguish layers: API heartbeat/health
without a matching `tool_start` points before MCP dispatch; `tool_start` without
`http_start` points within MCP dispatch; `http_start` plus API
`request_start`/`request_end` identifies the HTTP/API path. A Tunnel heartbeat
proves only that the wrapper observed its child process. It does not prove
remote connectivity.

## L2C isolated dogfood evidence

On 2026-12-04, an isolated Windows dogfood used a temporary data root, a
loopback-only Uvicorn port, and a dedicated `NOVEL_LOG_DIR`. A real MCP stdio
SDK client initialized, listed tools, and called the API. All 65 registered
tool names and serialized metadata matched `create_server()` locally. A
disposable project accepted a 40,800-character work premise and returned it
on read. The secret marker round-tripped in the response and was absent from
all diagnostic JSONL. 100 `project_get` calls completed with 27.501 ms minimum,
34.059 ms median, and 217.454 ms maximum in the recorded run. API and MCP
heartbeats were present; Windows metrics included RSS, handle count, and thread
count, with `loop_stalled=false` and zero inflight at the idle heartbeat.

At least one read trace was present in all six expected events:
`mcp.tool_start`, `mcp.http_start`, `api.request_start`, `api.request_end`,
`mcp.http_end`, and `mcp.tool_end` (example trace:
`282b2fd1-b763-40db-b10c-0de97f0e5817`). The final tool inflight count was zero.
Normal isolated API and MCP shutdown events were recorded. In separate fault
injection, only the owned isolated API process was stopped; the MCP tool returned
`BACKEND_UNAVAILABLE`, while `http_end` recorded `ConnectTimeout` with the same
trace as the domain-error `tool_end`.

The inspected Tunnel executable was the repository copy at
`MCP\.tools\tunnel-client\tunnel-client.exe`, version
`0.0.9+62b9b42f698ec5319d2115e0c0ff1dcf6557d7ae`. Its `--version` and `run
--help` were checked. No live Tunnel connection was started (`NOT_RUN`) to avoid
competing with the active connection. Mock Tunnel stream-drain and lifecycle
tests remain the wrapper evidence.

The already-known CI invariant failures are unchanged from `origin/main`: both
main and this branch contain migration 009 while the invariant expects only
through 008, and the workflow still asserts 59 tools while both source trees
register 65 (the 59-tool baseline plus six Style Analysis tools). This work
does not alter migrations or CI thresholds. Linux mypy typing failures were
fixed. Final Windows verification passed API `pytest -W error` with 271 tests
and 84.19% coverage, and MCP `pytest -W error` with 85 tests and 83.15%
coverage. Ruff check/format, normal and Linux-platform mypy, source-size,
repository-boundary, and compileall checks passed. No production process or
data was touched.
