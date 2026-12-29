# NovelProduction

NovelProduction is the repository for the novel-production system. It is
organized as a monorepo so shared domain logic, the MCP adapter, the FastAPI
backend, the React/Vite WEBUI, the story database, and project documentation
can evolve together.

## Directory structure

```text
CORE/      shared domain, database, and application services
MCP/       MCP adapter and stdio runtime
API/       Phase B FastAPI HTTP API
WEBUI/     React/Vite Phase D web UI
data/      repository-wide story database location
docs/      design specifications and implementation plans
```

Phase A through Phase D are complete. Phase D final stable WEBUI dogfood passed;
the WEBUI covers the Phase 1–3 administration surface with explicit Save and
conflict handling, production static serving, browser E2E, and stable
certification. Phase E is COMPLETE and Final Cutover is PASS. The Final Cutover
certified product/runtime baseline was
`9120d7b80c5035498995e0a03fcb716976ee966e`. The stable v1.0 runtime used migrations
001–005, and stable project `2126` was freshly recreated through the official
project-creation path. The canonical structured manuscript architecture is now
the stable baseline, including `document_json` persistence, the WEBUI Read/Edit
flow, TipTap explicit-save editing, and Narou export. The v1.0 baseline remains
documented at 59 MCP tools; Fiction Style Analysis v1.1 SA-I adds six tools
and Phase 5-B adds 51 explicit integrated Registry/Archive operations, for 116
current MCP tools. Existing tool contracts remain available. The API remains
`/api/v1`, and `API/` is the sole runtime data-access boundary
for the shared services. See the [Phase E Final Cutover report](docs/superpowers/reports/2026-08-31-phase-e-final-cutover.md)
for detailed evidence.

The old pre-cutover `2126` remains preserved at
`data\.phase-e-backup-2126-20260831-074618` pending a separate cleanup
decision.

Phase C converts `MCP/` into a stateless HTTP adapter. It preserves the
existing 55 project-data tool names, requires an explicit `project_id` on each
of them, and adds `project_list`, `project_get`, `project_create`, and
`project_update` for the v1.0 59-tool baseline. SA-I's separate six-tool group
is documented in `docs/features/fiction-style-analysis/detailed-design/16-external-agent-mcp.md`.
MCP uses one
shared HTTP client per process and fails closed with `BACKEND_UNAVAILABLE` when
the API cannot be reached; it has no CORE or SQLite fallback. No repository
story database or generated artifacts are committed.

The MCP API URL defaults to `http://127.0.0.1:8765` and can be overridden by
`NOVEL_API_URL` or the CLI `--api-url` option. FastAPI serves a production
frontend build when started with `--webui-dist`; API routes retain precedence
over the SPA fallback. The certified stable API/MCP/Tunnel/Connector runtime is
documented in the [Phase E Final Cutover report](docs/superpowers/reports/2026-08-31-phase-e-final-cutover.md).

Phase 5-B adds the `novel-archive` API client CLI in `MCP/`. It exposes each
published integrated Registry/Archive operation through a named command and
fixed REST route, requires an explicit integrated project UUID for scoped
operations, accepts structured REST request bodies as JSON, and preserves
paging and API error codes. It does not accept Archive filesystem root paths.
The [Phase 5-B route and client contract](docs/superpowers/specs/taskhub-973-phase5b-integrated-archive-clients.md)
records all MCP/CLI/REST mappings and unexposed Registry routes.

The WEBUI development and production-style run commands, trusted-LAN warning,
and isolated Chromium E2E workflow are documented in
`docs/runbooks/phase-d-webui.md`.

## Phase B API runtime

Run the API from `API/` with a temporary or otherwise disposable sandbox data
root. For example, in PowerShell:

```powershell
$sandboxData = Join-Path ([System.IO.Path]::GetTempPath()) "novelproduction-api-sandbox"
uv run --python 3.14 novel-api --data-root $sandboxData
```

Prepare Python 3.14 and sync each runtime directory from its locked dependencies:

```powershell
uv python install 3.14
uv sync --directory CORE --python 3.14 --locked
uv sync --directory API --python 3.14 --locked
uv sync --directory MCP --python 3.14 --locked
```

The default bind is `0.0.0.0:8765`. Host, port, and data root are configurable;
if the configured port cannot be bound, startup fails instead of selecting a
different port. The initial API has no authentication and is intended only for
a trusted LAN. Do not expose it directly to the public Internet.

Development CORS is disabled by default. A Vite development origin may be
enabled explicitly, for example with
`NOVEL_DEV_CORS_ORIGIN=http://127.0.0.1:5173`. Only that exact origin is
allowed; wildcard CORS is rejected.

## Data ownership

`data/` belongs to NovelProduction as a whole rather than to the MCP component.
The planned SQLite database will be the canonical source of truth for story
data; export formats such as Markdown or HTML will remain derived outputs.

### API diagnostic logs (L1A)

API and MCP JSONL diagnostics use `%LOCALAPPDATA%\NovelProduction\logs` by default. Set `NOVEL_LOG_DIR`, `NOVEL_LOG_LEVEL` (default `INFO`), and `NOVEL_LOG_ENABLED` (default enabled) for both processes. Files are UTF-8 UTC JSONL, named `api-<pid>-<instance>.jsonl` or `mcp-<pid>-<instance>.jsonl`; each instance rotates at 10 MiB with five backups. At startup, each component prunes only its own log groups for exited processes: groups older than 14 days or beyond the newest 20 completed groups are removed with all five rotation generations. Current, live, or indeterminate processes are preserved. During a long-running process, heartbeat monitoring performs the same prune hourly.

When logging is enabled, API and MCP write a `heartbeat` event every 60 seconds. It includes uptime, RSS, process handle count on Windows, OS thread count when available, inflight count and oldest inflight age, and event loop progress age. MCP separates `tool_inflight_count` from `http_inflight_count`; `inflight_count` is their sum. A lightweight async task updates loop progress every 5 seconds; `loop_stalled` becomes true when progress is more than 15 seconds old. Long requests remain visible as inflight without implying the loop is stalled. Unsupported or failed process metrics are `null`. A separate daemon thread writes heartbeats while the event loop is blocked, but a process-wide pause such as GIL starvation or process suspension prevents observation. MCP stdio remains JSON-RPC-only on stdout. MCP tool and HTTP request events share a trace ID, and the API records it as `trace_id`; logs omit request arguments, raw paths, bodies, headers, and response content. The optional Tunnel wrapper and its observation limits are documented in [the Tunnel diagnostics runbook](docs/runbooks/tunnel-diagnostics.md). Isolated stdio and continuous-load acceptance (L2C) remain future work. Keep the existing startup commands unchanged; inspect the newest API or MCP JSONL file for `heartbeat`, `request_start`/`request_end`, or `tool_start`/`tool_end` events.
