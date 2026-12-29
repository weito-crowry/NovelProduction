# Novel Production MCP

This directory is the Novel Production MCP component of the NovelProduction
monorepo.

## Current status

Phase C and Phase 5-B are implemented. Shared SQLite lifecycle, migrations,
configuration, errors, models, repositories, initialization, and domain
services are owned by sibling packages and reached at runtime only through the
`API/` HTTP service. This directory contains the stateless MCP HTTP adapter,
stdio runtime, and `novel-archive` CLI. The MCP server exposes 116 tools: the
preserved 59-tool project-data and project-management baseline, six Style
Analysis tools, and 51 explicit integrated Registry/Archive API operations.

Every project-scoped call requires an explicit `project_id`; MCP does not keep
selected-project state. The adapter uses one shared `httpx.AsyncClient` per
process, validates project identity in successful responses, preserves API
error details, and fails closed when the API is unavailable. It does not import
CORE or access SQLite directly, and it has no direct-DB fallback. No repository
`story.db` or generated story artifacts are part of the project.

Integrated Archive tools require `integrated_project_id` on every Archive or
Registry detail operation. Tool names map to fixed REST routes; callers cannot
submit arbitrary API paths. Request bodies are JSON objects validated by the
Phase 5-A strict REST models. Novel-only Registry creation additionally
requires exactly one nonblank `novel_slug` field and rejects Archive path or
project fields before sending the request. Reads preserve REST paging, and MCP
returns an explicit `RESPONSE_TOO_LARGE` error when the serialized result
would exceed its 60 KiB response budget. It never joins pages automatically.
Registry operations that require a caller-supplied Archive filesystem root
are not exposed by the MCP/CLI clients.

The `novel-archive` CLI shares the configured API target with MCP through
`NOVEL_API_URL` and accepts the existing `--api-url` override. It emits JSON,
returns 0 for success, 1 for API/backend errors, and 2 for invalid command
input. Large structured request bodies can be passed with `--body-file`,
including `-` for stdin. The complete route/input/output mapping is in
`../docs/superpowers/specs/taskhub-973-phase5b-integrated-archive-clients.md`.
For example:

```powershell
uv run --project MCP novel-archive archive-source-acquire-http `
  --integrated-project-id 00000000-0000-0000-0000-000000000001 `
  --body-json '{"url":"https://example.invalid/thread/1"}'
```

## Target stack

- Python 3.14+
- Official MCP Python SDK v2
- `httpx` for the API client
- stdio transport first
- Tool-only MCP surface; no widget or web UI in Phases 1–3

The detailed design and phase plans are in
`../docs/superpowers/specs/` and `../docs/superpowers/plans/`.
