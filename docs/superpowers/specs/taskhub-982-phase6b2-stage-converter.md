# TaskHub #982 Phase 6-B2 stage converter

Updated: 2026-12-30
Parent: TaskHub #979
Dependency: Phase 6-B1 PR #54, merge `a7c74bacfbe35ed98a868909a112c9df80378371`
Status: stage-only converter and versioned crosswalk ledger.

## Scope

This phase converts only a verified Phase 6-B1 restore stage. It does not inspect or write a live AAArchive root, a Novel `story.db`, an existing Registry, a service, or a routed application root. It does not run migration 005, parse source text, create captures from old fetch rows, create draft/source snapshot/adoption rows, or cut over a service.

The B1 restore stage remains the lossless copy of each selected `archive.sqlite3` and its raw files. The B2 output is a separate new directory. Both the source stage and the B2 output are retained as evidence; B2 never edits or promotes the B1 stage.

## Projection rule

The only target mapping implemented is legacy `raw_artifacts` to Phase 3 source-store `raw_artifacts`. A row is projected only when all of these facts are explicit and verified:

- the source table has a legacy primary key and includes `sha256`, `size_bytes`, `relative_path`, and `created_at`;
- the digest is valid, the size and creation value are present, and the path is exactly `raw/<sha256>.bin`;
- the referenced file exists in the B1 stage and its byte size and SHA-256 match the row;
- the selected database is a B1 `archive` role, is schema v7, and contains exactly one `projects.id` UUID;
- the operator supplies a canonical stable workspace UUID for that selected archive database.

The raw file bytes are copied from the B1 stage into the new source-store stage and verified again. The source row's original path, database, and payload stay intact in the B1 stage. The converter does not create a `sources` or `source_captures` row because the available evidence does not establish an exact legacy source-seed/fetch identity for every raw artifact.

Every legacy table row receives a `row_crosswalk` entry. Other tables and raw-artifact rows that fail the explicit mapping are marked `unprojected_legacy_preserved`, with a reason and source-row hash. The B1 stage is the content authority. Rows without a primary key use a SQLite rowid locator and remain unprojected. Reports include source, candidate, projected, and unprojected counts and always set `full_parity=false`.

## Identity, state, and retries

An operation identity is the hash of:

`backup_set_id + stable_workspace_id + legacy_project_uuid + source_table + target_store + transform_version`

The ledger records the complete tuple, table fingerprint, source row count, candidate/projected/unprojected counts, operation state, and a row-level crosswalk. Row identity is `(workspace_id, archive_uuid, source_table, legacy_pk_json)`. The ledger contains row hashes and keys, not source row bodies.

The output has a unique hidden `.wip` sibling while an operation is incomplete. `resume` requires the same B1 manifest hash, selected B1 archive asset IDs, stable workspace IDs, table hashes, and transform version. A changed identity or input fails closed. Target artifacts are published without replacement; an existing artifact is reused only after exact hash, size, path, and metadata checks. Target-store writes and ledger writes are separate transactions, so retry checks both sides and fills only missing crosswalk rows.

The CLI redacts source payloads and paths. It summarizes every source table with source, target-candidate, projected, and unprojected row counts. Keep `request.json`, the ledger, and the B2 output stage with the private stage data. Do not commit them or paste them into TaskHub.

## Commands

Run from `CORE` using the existing Python environment. `<b1-stage>` must be a completed B1 restore stage. `<unique-output-stage>` must not exist, must be outside the source stage, and must have an existing parent directory. Use `verify` to read the eligible archive database asset IDs; `isolated_archive` entries are not eligible for apply.

```powershell
uv run python -m novel_core.phase6_conversion.cli verify `
  --source-stage D:\<private-stage>\restore-<id>

uv run python -m novel_core.phase6_conversion.cli dry-run `
  --source-stage D:\<private-stage>\restore-<id> `
  --archive <archive-asset-id>=<stable-workspace-uuid>

uv run python -m novel_core.phase6_conversion.cli apply `
  --source-stage D:\<private-stage>\restore-<id> `
  --output-stage D:\<private-stage>\phase6b2-<unique-name> `
  --archive <archive-asset-id>=<stable-workspace-uuid>

uv run python -m novel_core.phase6_conversion.cli resume `
  --source-stage D:\<private-stage>\restore-<id> `
  --output-stage D:\<private-stage>\phase6b2-<unique-name> `
  --archive <archive-asset-id>=<stable-workspace-uuid>

uv run python -m novel_core.phase6_conversion.cli verify `
  --source-stage D:\<private-stage>\restore-<id> `
  --output-stage D:\<private-stage>\phase6b2-<unique-name>
```

`verify` checks the B1 manifest, current files, SQLite/FK/raw checks, and B1 restore report. With `--output-stage`, it also recomputes table and row hashes from the B1 copy and checks every operation and crosswalk entry against that source. For every projected row it requires the target source-store `sha256`, `size_bytes`, `relative_path`, and `created_at` to match the original B1 row, alongside the B2 request, target raw contents, and exact output file inventory. This source-bound CLI check is the acceptance check for legacy-to-target correspondence.

The `verify_conversion_stage` API is source-independent: it checks the B2 ledger, report, target raw contents, and output inventory, but cannot prove that target metadata still matches the B1 legacy row. Its `complete` status is limited to output-stage integrity and does not claim that correspondence. `dry-run` writes nothing. `apply` refuses an existing output or work stage. `resume` reuses only the matching work stage, or performs source-bound verification of a completed identical output.

## Rollback

No production cutover is part of B2. If the output is rejected, stop using that conversion output and continue to treat the untouched B1 stage and its legacy database/raw files as the source evidence. Keep both stages and their reports for diagnosis. Do not replace, delete, or repair the legacy source. A later phase can build a corrected unique conversion output from a separately verified B1 stage.

## Acceptance boundary

Fixture acceptance covers same numeric legacy PKs in different workspaces, exact raw projection, failed-fetch and curation history remaining unprojected, duplicate UUID isolation, missing or mismatched raw rejection at the B1 stage gate, changed input rejection, existing destination refusal, untrusted paths, interrupted apply/resume, idempotent completed resume, and source-stage immutability. No real data stage is selected or converted in this phase.

The observed A06 copy is schema v6, duplicates A05's UUID, and lacks 148 referenced raw files. It is excluded from active projection. A B1 stage containing that raw mismatch is not eligible for B2 apply, so the converter records no fabricated successful import for A06. The failed A02 fetch records also remain legacy-only.
