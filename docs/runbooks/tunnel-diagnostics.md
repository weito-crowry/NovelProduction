# Tunnel diagnostics

This optional Windows launcher wraps the existing `tunnel-client run` command.
It does not create or edit profiles, and it does not change the profile name or
credentials. The installed executable inspected for L2B is
`D:\FX-LLM\.tools\tunnel-client\tunnel-client.exe`, version
`0.0.21+714f2d67844b660af25754f1d19b0360b346b13b`; this differs from the
requested `0.0.9`. Its observed command syntax is `run --profile <profile>`.
The help output exposes an in-memory admin UI log buffer but no confirmed
persistent safe event stream. No child output patterns were confirmed, so the
launcher discards raw stdout/stderr and does not infer connection state.

## Existing direct startup

Keep the existing startup path and selected profile unchanged. For a direct
client launch, retain the same command shape:

```powershell
$tunnelClient = "D:\FX-LLM\.tools\tunnel-client\tunnel-client.exe"
$tunnelProfile = "<existing-profile-name>"
& $tunnelClient run --profile $tunnelProfile
```

The existing FX-LLM supervisor command remains available when that is the
configured operating path:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\manage_fxllm_mcp_tunnel.ps1 -Mode run
```

## Optional diagnostic wrapper

Run from the NovelProduction checkout, substituting the already selected
profile name without opening or changing the profile:

```powershell
$tunnelProfile = "<existing-profile-name>"
uv run --directory MCP python -m novel_mcp.tunnel_diagnostics `
    --profile $tunnelProfile `
    --executable "D:\FX-LLM\.tools\tunnel-client\tunnel-client.exe"
```

The existing FX-LLM management script's parameter default is
`fxllm-local-stdio`; keep the profile already selected by your current startup
command if it differs. That script and profile are not modified here.

The wrapper uses `shell=False` and passes the profile unchanged to
`tunnel-client run --profile`. `--executable` can point to another installed
client; `TUNNEL_CLIENT_EXE` or `PATH` supplies the default. Ctrl+C is allowed to
reach the child normally. If it does not exit, the wrapper waits five seconds,
then terminates and, if necessary, kills only the child process it started.
The API, MCP server, Tunnel profile, and other processes are not stopped or
changed by the wrapper.

## Logs and limits

With logging enabled, JSONL is written to `%LOCALAPPDATA%\NovelProduction\logs`
or `NOVEL_LOG_DIR` as `tunnel-<wrapper-pid>-<instance>.jsonl`. Configure
`NOVEL_LOG_LEVEL` and `NOVEL_LOG_ENABLED` as for API/MCP. Rotation is 10 MiB
with five backups; startup and hourly pruning retain the newest 20 completed
Tunnel process groups and remove groups older than 14 days. Active and
indeterminate process groups are preserved.

The wrapper records `tunnel_start`, `tunnel_child_start`, `heartbeat`, and
`tunnel_exit`, including wrapper/child PIDs, exit code, uptime, output byte
counts, and available child metrics (otherwise `null`). It drains stdout and
stderr on separate daemon threads and never saves raw output. The installed
client's connection, disconnect, reconnect, and spawned MCP state are not
observed by these events. `tunnel_start` means only that the child was launched;
it does not mean the remote tunnel is connected. MCP stdout remains a separate
JSON-RPC stream when the client starts it.

Before a manual restart, preserve the newest `tunnel-*.jsonl` file and inspect
the last `heartbeat` and `tunnel_exit` records. The wrapper's `tunnel_exit`
records only the child exit code; it does not archive or expose profile data.
Do not treat absent heartbeat events as proof of a connection failure: logging
may be disabled, unavailable, or the wrapper process may have stopped. Live
Tunnel connectivity and isolated stdio/load/fault-injection acceptance remain
L2C or operational acceptance work.
