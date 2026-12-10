# NovelProduction Operations Diagnostics Design

## Intent

Improve the local NovelProduction manager so an operator can distinguish a
healthy API or Tunnel wrapper from an MCP session that can actually initialize,
list tools, and read projects. Add a repeatable `Restart` command while keeping
the existing Start, Stop, Status, and ApiOnly behavior.

The 2026-12-11 incident is not assigned a root cause by this change. A local
stdio MCP call is evidence about the local API/MCP path only; it does not prove
that the running Tunnel session or ChatGPT can reach it.

## Goals and non-goals

- Add a shared Tunnel-then-API stop and API-then-Tunnel start sequence for
  Restart. Do not run later lifecycle steps after a failed step.
- Make Status bounded and read-only with individual PASS/FAIL/SKIP/INFO checks,
  a summary state, and useful sanitized failure details.
- Probe the API HTTP response and perform a real MCP stdio initialize,
  tools/list, and read-only project_list call.
- Preserve process identity checks, port-owner protection, data-root validation,
  and atomic state persistence.
- Accept API listeners owned by descendants of the identity-verified managed
  root; reject unrelated or mixed listener owners.
- Keep migration paths, state paths, profile contents, credentials, and the
  local runbook out of Git.
- Track a generic Manager template with explicit local configuration
  placeholders and a repeatable reapplication procedure; retain the
  machine-configured Manager as a local untracked asset.
- Do not restart or stop the running production service during this work.
- Do not write projects, drafts, or databases. Do not claim external Tunnel or
  ChatGPT connectivity was tested.

## Existing behavior

`scripts/ops/Manage-NovelProduction.ps1` and
`docs/runbooks/main-pc-migration.md` are untracked local migration assets. The
manager contains machine-specific data and migration paths, so the selected
approach keeps that file local while tracking its generic template and
reapplication contract. The local script changes only at the operations
connection points and compatibility checks needed by this implementation. The
repository has no in-repo consumer of its current key-value Status output.

The existing `project_list` tool makes a read-only API GET. The MCP SDK is
already a runtime dependency. Existing Tunnel health/readiness and lifecycle
diagnostics observe local process/HTTP state but have no supported operation
that interrogates an already-running Tunnel MCP session.

## Approaches

1. Track the entire manager after moving local settings into a new external
   config file. This makes the wrapper itself reviewable, but changes the
   deployment/configuration model and risks sweeping migration-specific values
   into source control.
2. Track a reusable PowerShell operations module, MCP SDK probe, tests, and
   usage contract; make a minimal local connection change to the existing
   manager. This preserves its local configuration and is the selected approach
   because the user explicitly requested tracked generic diagnostics and a
   minimal local script integration.

## Behavior contract

`Restart` runs the same stop and start operations used by Stop and Start. It
stops Tunnel/MCP before API and starts API before Tunnel. A failure ends the
sequence and reports the failed stage. A Tunnel start failure leaves a healthy
API running, matching the existing Start contract.

Before either stop callback, Restart performs a read-only startup preflight.
Full Restart validates required runtime paths, recorded staging acceptance,
the imported profile and credential reference, and current port ownership.
ApiOnly Restart first checks Tunnel process/listener state; an active Tunnel or
an unavailable listener query aborts without state or process changes. Once
Tunnel is confirmed stopped, ApiOnly validates only API startup requirements
and staging acceptance. The exact `CmdletizationQuery_NotFound,Get-NetTCPConnection`
result represents an empty listener set; other query failures remain unknown.

Profile inventory uses the tunnel client's `profiles list --json` command.
The measured client output is an array of `{name,path}` records with absolute
paths. Parse the JSON as an input object and enumerate records explicitly so
Windows PowerShell 5.1 does not treat the full array as one record. Inventory
runs from the checkout root; Python inspection runs from `MCP` and receives the
profile path as a correctly quoted argv element. The local Manager retains its
retired-checkout roots in local configuration and rejects matching profile
references; the tracked template uses a placeholder for those roots.

`Restart -ApiOnly` restarts API only when no managed Tunnel process and no
listener on the configured Tunnel health port are present. If a Tunnel appears
active, it reports the conflict and changes nothing; the operator can use a
full Restart to restart the pair intentionally.

Status reports process identity, API health response, API port ownership,
profile execution configuration and credential-reference availability,
Tunnel healthz/readyz, and the result of the local MCP stdio probe when API
health permits it. The stdio probe runs a separate child process; its result is
labelled local. The Tunnel/ChatGPT route is always `NOT_CHECKED`.

The separate MCP stdio child has a 16-second total process bound with cleanup;
each MCP operation has a 10-second wait. Failure details identify a sanitized
phase/cause. Profile failures distinguish inventory from execution inspection
without printing profile values or credential contents. Stop refuses a recorded
PID whose executable or start time no longer matches and leaves the process and
state record untouched.

Human output uses colored status labels when the console supports them and
keeps text labels when it does not. Machine-readable JSON and an optional legacy
key-value format are available for callers. Summary states include
`LOCAL_HEALTHY`, `API_ONLY`, `STOPPED`, `DEGRADED`, and
`DIAGNOSTIC_UNAVAILABLE`. Exit codes distinguish normal local states, observed
degradation, and inability to run required diagnostics.

The manager stores the result in PowerShell's `$LASTEXITCODE` for the current
session. A separate PowerShell process can propagate it with `exit
$LASTEXITCODE` in its `-Command` wrapper.

The tracked template replaces only the staged data root, staging report,
WebUI dist, state file name, and retired-checkout roots with placeholders. The
tracked template and its parity test contain no configured machine paths,
profile contents, or credentials.

## Verification

Run the PowerShell lifecycle and formatter tests in Windows PowerShell. Run
MCP-probe fixture tests with the checkout's Python 3.14 environment. Validate
Status and a real local stdio read-only project_list against the current running
service. Exercise Restart only against fixture callbacks; do not Stop or
Restart the production process.
