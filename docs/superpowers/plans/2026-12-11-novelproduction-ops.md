# NovelProduction Operations Restart and Diagnostics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a tracked reusable operations module and real local MCP probe, then connect the local manager with a minimal untracked edit.

**Architecture:** A Python CLI uses the existing MCP SDK to start a bounded stdio server child and call read-only `project_list`. A tracked PowerShell module owns lifecycle sequencing, status classification, formatting, and a JSON result contract; the machine-configured local manager supplies its existing process, API, Tunnel, and profile observations.

**Tech Stack:** Windows PowerShell 5.1, Python 3.14, existing MCP SDK, pytest.

**Spec:** `docs/superpowers/specs/2026-12-11-novelproduction-operations-design.md`

## Global Constraints

- Do not Stop or Restart the live production API or Tunnel.
- `project_list` is the only MCP tool called by Status and is read-only.
- The external Tunnel/ChatGPT route remains `NOT_CHECKED`.
- Keep migration data roots, staging reports, local profile contents, credential values, state paths, and the migration runbook out of committed changes.
- Preserve process identity validation, untracked port-owner protection, staged data-root validation, and atomic state writes.
- Exercise PowerShell lifecycle behavior with fixture callbacks and run the manager with Windows PowerShell.

## Review Focus

- A Tunnel already active during `Restart -ApiOnly` must cause zero lifecycle calls; test in Task 2.
- A failed stop/start stage must prevent all later stages; test both tunnel-stop and API-start failures in Task 2.
- A healthy API port is occupied by the expected managed process, while any other owner is a failure; test in Task 2.
- API port ownership may belong to a child of the identity-verified root; mixed or unrelated listeners fail; test in Tasks 2 and 3.
- `readyz` success with MCP JSON-RPC error or timeout must be DEGRADED; test in Tasks 1 and 2.
- A local MCP success must not imply Tunnel or ChatGPT success, and probe errors must not include credentials or project payloads; test in Tasks 1 and 2.

---

### Task 1: Bounded local MCP stdio probe

**Files:**
- Create: `MCP/src/novel_mcp/ops_probe.py`
- Test: `MCP/tests/test_ops_probe.py`
- Modify: `MCP/tests` only if test fixtures need a focused helper

**Interfaces:**
- Produces: `python -m novel_mcp.ops_probe --api-url <url> --timeout-seconds <n>` emits one sanitized JSON object and exits 0 only after initialize, `notifications/initialized`, tools/list containing `project_list`, and a successful read-only `project_list` call.
- Result fields include `outcome`, `phase`, `tool_count`, optional `error_code`, and `exception_type`; never include project data, raw response text, or credentials.

- [x] Write fixture tests `test_probe_returns_ok_after_initialize_list_and_read_only_project_list`, `test_probe_returns_jsonrpc_error_without_raw_body`, `test_probe_times_out_and_cleans_up_stdio_child`, `test_probe_reports_missing_project_list_tool`, and `test_probe_suppresses_secret_payload_and_stderr`.
- [x] Run `.venv\Scripts\python.exe -m pytest tests\test_ops_probe.py -q` from `MCP`; confirm the new tests fail because the probe module is absent.
- [x] Implement the CLI with `stdio_client`, `ClientSession`, bounded awaits, `TemporaryFile` for child stderr, and context-managed child cleanup.
- [x] Run the focused tests and confirm timeout cleanup and sanitized JSON behavior.
- [x] Run `.venv\Scripts\python.exe -m pytest tests\test_ops_probe.py -q` from `MCP`.

### Task 2: Tracked PowerShell lifecycle and status module

**Files:**
- Create: `scripts/ops/NovelProduction.Operations.psm1`
- Create: `scripts/ops/tests/Run-OperationsTests.ps1`

**Interfaces:**
- `Invoke-NovelProductionStop` composes `StopTunnel` then `StopApi`; `Invoke-NovelProductionStart` composes `StartApi` then `StartTunnel` unless `-ApiOnly` is set.
- `Invoke-NovelProductionRestart` composes those shared Stop and Start helpers from four callbacks and a Tunnel-active probe; it stops at the first failure.
- `Invoke-NovelProductionBoundedProcess -FilePath -Arguments -TimeoutSeconds -WorkingDirectory` bounds helper/profile command runtime, kills only the spawned process tree on timeout, and returns outcome, exit code, stdout, exception type, and process ID without exposing stderr.
- `Resolve-NovelProductionStatus -Observation <object>` returns `OverallState`, `ExitCode`, and normalized `Checks`.
- `Format-NovelProductionStatus -Report <object> -Format Human|MachineReadable|Legacy` returns text lines or JSON; `Write-NovelProductionStatus` applies console colors while preserving status text.

- [x] Add lifecycle and bounded-process fixture assertions, including callback order, stop-on-failure, explicit failing stage, ApiOnly refusal, and timeout cleanup.
- [x] Run `powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\ops\tests\Run-OperationsTests.ps1`; confirm expected tests fail before module implementation.
- [x] Implement the shared Stop/Start helpers, Restart sequencing, state classification, legacy key compatibility, explicit external `NOT_CHECKED`, and exit codes from the design.
- [x] Add Status fixtures for normal states, an occupied port with the API stopped, process/port/profile/health failures, MCP errors and timeout, diagnostic unavailability, secret suppression, and output compatibility.
- [x] Run the PowerShell test script and confirm all assertions pass.

### Task 3: Minimal local manager integration

**Files:**
- Modify locally: `scripts/ops/Manage-NovelProduction.ps1` (keep untracked)
- Test: fixture integration in `scripts/ops/tests/Run-OperationsTests.ps1`

**Interfaces:**
- `-Mode` adds `Restart`; `-ApiOnly` keeps its existing Start behavior and follows the explicit Restart contract.
- `Status` defaults to Human and accepts a machine-readable format selector; all probes are bounded and read-only.
- Existing Start and Stop commands continue to call the existing API/Tunnel startup, state, port, identity, and shutdown functions.
- API listener ownership accepts the verified managed root process or its process-tree descendants; any mixed/unrelated listener remains an error.
- Lifecycle exceptions name the failed phase and state which later action was not run; a Tunnel start failure leaves the already-started API running.

- [x] Extend the fixture test with AST-based `Test-ManagerValidateSetContainsRestart` and `Test-ManagerImportsTrackedOperationsModule` assertions; run it and confirm both fail against the original local manager.
- [x] Run the Windows PowerShell fixture test script and confirm the new integration assertions fail before editing the manager.
- [x] Import the tracked module, factor existing Stop and Start bodies into shared actions, implement Restart and status observation mapping, and report stopped versus already-stopped.
- [x] Keep local path/profile configuration unchanged and compare the resulting manager against its recorded original hash and backup.
- [x] Run the fixture tests; do not call manager Start, Stop, or Restart against production.
- [x] Verify API listener classification for managed descendants, unrelated processes, and mixed listeners using an isolated parent-PID fixture.
- [x] Verify each failed Restart stage is named and prevents later callbacks; a Tunnel start failure leaves API running.

### Task 4: Usage contract and live read-only acceptance

**Files:**
- Create: `docs/runbooks/novelproduction-operations.md`

**Interfaces:**
- Document mode usage, `ApiOnly` Restart behavior, status states/formats/exit codes, diagnostic limits, and how to run an intentional user-authorized production Restart later.

- [x] Document Human, MachineReadable, and Legacy Status outputs, exit-code meanings, log/cause-layer summaries, and the external `NOT_CHECKED` boundary.
- [x] Run Windows PowerShell fixture tests and the focused MCP probe tests again.
- [x] Run the new `Status` read-only on the active service and verify the separate local stdio probe completes `project_list`; verify the external path still says `NOT_CHECKED`.
- [x] Inspect the Git diff and staging list to confirm the migration runbook and machine-specific settings are absent.
- [x] Commit tracked code/docs/tests on the task branch, push only that branch, report to TaskHub #608, and set `review_pending`.
