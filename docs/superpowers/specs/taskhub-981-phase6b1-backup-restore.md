# TaskHub #981 Phase 6-B1: Backup Set and Isolated Restore

Updated: 2026-12-30
Parent: TaskHub #979
Dependency: Phase 6-A PR #53, merge `af607ae87112fdc04f75f95210c9bc6b38657ed1`
Scope: backup, manifest, verification, and isolated stage restore tooling only.

## Scope and data boundary

The implementation is the standard-library-only `novel_core.phase6_backup` package. It is callable with `python -m novel_core.phase6_backup.cli` from `CORE`. API, CORE runtime services, MCP, and WebUI do not call it automatically. It does not stop or restart services, discover a serving root from recent settings, initialize a data root, run migration 005, project legacy rows into new stores, repair source files, or promote a stage. Phase 6-C data rehearsal and Phase 6-B2 row conversion remain separate work.

Every command requires explicit `--root ROLE:ALIAS=PATH` selections where applicable. The selected paths are the complete scope; the tool does not read the runbook or infer the current live root. Root roles are:

| Role | Selection behavior |
| --- | --- |
| `archive` | `archive.sqlite3` at the selected root and in its immediate child directories, plus each selected workspace's `raw/` tree. This covers the configured-root shape and avoids silently absorbing deeper copies. |
| `isolated_archive` | Recursively find isolated `archive.sqlite3` files and their `raw/` trees. Use a separate alias and preserve duplicate UUIDs as separate entries. Duplicate UUID groups are marked for explicit later resolution and are not eligible for automatic activation. |
| `registry` | Select `registry.sqlite3` directly, a `.registry` directory, or a data root containing `.registry/registry.sqlite3`. An absent registry is recorded as absent. |
| `internal_archive` | Select the internal Archive root or `workspaces` directory. Enumerate each known independent Phase 3 SQLite store and the workspace `raw/` tree. |
| `novel` | Recursively select every `story.db` and its sibling `project.json` when present. A hidden or unregistered story DB is retained without a guessed project slug. |

Aliases must be unique and use short ASCII letters, digits, dot, underscore, or hyphen. A source file selected twice is an error. A symlink or junction encountered under a selected tree is an error. A destination cannot overlap a selected source, contain an existing `.git` ancestor, or reuse an existing backup or stage path.

The private backup directory contains database and raw payloads and is not a Git artifact. Its `manifest.json` contains the selected absolute root paths and private identities. The adjacent `report.json`, CLI stdout, and optional `--report-json` output contain counts and check states only. Never put a backup directory, private manifest, source payload, credentials, or story text in Git or a TaskHub comment.

## Consistent copy boundary

An operator must stop every writer using the owner service's documented procedure, confirm all selected roots are covered, and then pass a structured quiescence attestation. This tool never performs service control. Listener absence or absence of WAL files does not satisfy the attestation. The tool records source DB sidecar presence and byte sizes, copies each present `-wal`, `-shm`, and `-journal` beside its database, records absent sidecars, streams file bytes in 1 MiB chunks, and checks file stat/hash after copy and again across the source set before publishing.

These checks detect a source file change while the set is copied. They cannot prove that an unknown external writer did not race between checks. The manifest records this limit as `external_writer_race_exclusion: not_provable_by_file_checks_alone`. A successful consistency claim still requires the operator attestation and an actual offline writer boundary; filesystem checks do not replace it.

SQLite is opened only with a read-only URI and `PRAGMA query_only=ON`, against the copied database set. No source migration, `user_version` write, checkpoint, `VACUUM`, or repair is performed. The copy keeps the observed WAL/journal cohort instead of pretending a DB-only copy is complete. If the copied cohort cannot be read and validated, the set is `partial`.

## Manifest v1

`manifest.json` is UTF-8 JSON with sorted keys and compact separators. The top-level keys are:

| Key | Contents |
| --- | --- |
| `manifest_version` | Stable integer `1`. |
| `backup_set_id` | Canonical UUID used by backup and resume operations. |
| `status`, `valid` | `complete`/`true` only when required checks pass; otherwise `partial`/`false`. |
| `created_at_utc`, `completed_at_utc` | UTC ISO-8601 timestamps ending in `Z`. |
| `generator` | Tool name and generator version. |
| `consistency` | Boundary mode, evidence hash, aliases, sidecar handling, and the external-writer limitation. |
| `source_roots` | Private role, alias, and selected absolute root. |
| `files` | Per-file asset ID, role, alias, safe source-relative and backup-relative paths, kind, workspace key, byte size, and SHA-256. Database files, sidecars, raw files, and project metadata are distinct records. Backup-relative paths start with the alias, for example `<alias>/archive.sqlite3`. |
| `databases` | Database file link, private workspace identity/path, role, project identity when available, per-sidecar observation, and inspection results. |
| `raw_artifact_checks` | DB asset link, expected SHA-256/size, matching file asset IDs, and `ok`, `missing`, `hash_or_size_mismatch`, or invalid/unsupported result. |
| `registry_resolution` | Count-only resolution result for Archive workspace/project links and Novel project links. |
| `checks` | Aggregate file, SQLite, migration, FK, raw, registry, project-metadata, and draft-lineage states. |

Each database inspection records `PRAGMA user_version`, deterministic schema SHA-256, table row counts, available `schema_migrations(version, checksum)` entries, integrity/FK counts, Archive project UUIDs, migration 005 presence/checksum, and draft lineage counts. Novel draft validation checks contiguous episode revisions and each parent pointing to the preceding revision. Registry validation resolves each Archive UUID with the workspace root recorded in Registry and each Novel slug to an explicitly selected story DB. No body, draft JSON, URL, credential, or raw payload content is copied into a report or log.

Archive UUID duplicates are kept as separate database entries. `isolated_archive` records have `logical_origin=isolated_legacy_archive_copy` and `active_dataset_eligible=false`. Duplicate UUID groups carry `preserve_and_resolve_explicitly`; no hash-based workspace merge or raw fill is attempted. A missing A06 raw reference makes the set `partial`.

## Commands

Run from `CORE` with the existing Python 3.14 environment. Use a destination outside the repository and outside every source root.

```powershell
uv run python -m novel_core.phase6_backup.cli inventory `
  --root archive:aa=D:\<operator-selected-archive-root> `
  --root isolated_archive:a06=D:\<operator-selected-a06-root> `
  --root registry:registry=D:\<operator-selected-data-root> `
  --root internal_archive:internal=D:\<operator-selected-internal-root> `
  --root novel:novel=D:\<operator-selected-novel-data-root>
```

`inventory` is list-only. It reports selected file/database counts and estimated bytes. It does not claim a common copy boundary or copy anything. Use `backup --dry-run` to check the explicit destination, overlap, free space, and approximate bytes; it still does not attest writer quiet or copy files.

Quiescence evidence is a private JSON input. Its exact shape is:

```json
{
  "format_version": 1,
  "mode": "offline-writer-quiescence",
  "checked_at_utc": "2026-12-30T00:00:00Z",
  "source_root_aliases": ["a06", "aa", "internal", "novel", "registry"],
  "writers_stopped": true,
  "operator_attested": true,
  "verification_method": "all_writer_owners_confirmed_stopped"
}
```

The alias list must exactly match the selected roots. The evidence is an operator assertion; the tool validates its shape and hash but does not query services or infer writer state.

```powershell
uv run python -m novel_core.phase6_backup.cli backup `
  --root archive:aa=D:\<operator-selected-archive-root> `
  --root isolated_archive:a06=D:\<operator-selected-a06-root> `
  --root registry:registry=D:\<operator-selected-data-root> `
  --root internal_archive:internal=D:\<operator-selected-internal-root> `
  --root novel:novel=D:\<operator-selected-novel-data-root> `
  --destination-root E:\<operator-selected-backup-parent> `
  --backup-set-id <new-uuid> `
  --quiescence-evidence E:\<private-evidence-file>.json

uv run python -m novel_core.phase6_backup.cli verify `
  --backup E:\<operator-selected-backup-parent>\<backup-set-id>

uv run python -m novel_core.phase6_backup.cli restore `
  --backup E:\<operator-selected-backup-parent>\<backup-set-id> `
  --stage E:\<operator-selected-stage-parent>\<new-unique-stage-name>
```

`verify` is read-only. `restore --dry-run` verifies the complete backup and checks the explicitly selected new stage destination without copying. `restore` validates the source set before creating a stage. It copies to a unique hidden operation directory, rechecks file hashes/sizes, SQLite integrity/FK, schema/migration ledger, raw references, Registry identities, project metadata, and draft lineage, writes `restore-report.json`, then atomically renames to the new stage path. It does not initialize an existing data root or execute migration 005. The stage retains a private copy of `backup-manifest.json` as restore evidence.

## Resume and failure behavior

| Condition | Result |
| --- | --- |
| Same ID and same selected roots after a completed backup | Verify and return the existing set. Never overwrite it. |
| Interrupted backup | Keep `.<backup_set_id>.wip` with `operation-state.json`. Resume with the same ID, exact roots, and same evidence using `backup --resume`. Source inventory hashes and signatures must still match. |
| Interrupted restore | Keep a hidden work directory beside the selected stage. Resume with the same backup and exact stage path using `restore --resume`. No stage is published before all checks pass. |
| `partial` backup, changed manifest/file, bad size/hash, SQLite error, FK violation, unresolved Registry link, bad draft chain, or missing raw | Report `partial` or fail; do not restore or publish a stage. The source remains unchanged. Missing raw is reported, never filled from another workspace. |
| Changed source stat/hash or sidecar set during backup | Stop with an incomplete operation state. A successful set is not published. |
| Existing destination or stage | Refuse. No directory is overwritten. A previously completed same-ID operation is reused only after its checks pass. |
| Insufficient free space or write permission | Fail before copy begins. The required byte estimate is the sum of selected source files; no arbitrary reserve is imposed. |
| Unsafe relative path or link/junction in selected tree | Fail without following it. |
| Explicitly discard a known incomplete operation | `discard --operation-kind backup --operation-id <id> --destination-root <parent>` or `discard --operation-kind restore --operation-id <id> --stage <stage-path>`. The tool checks its own operation marker before removing only that hidden work directory. |

CLI exit code `0` means complete/verified, or a successful list/dry-run. Exit code `2` means failure or `partial`. Reports use `status=complete`, `partial`, `dry_run`, `inventory_only`, or `failed`. A `partial` backup may be atomically retained for diagnosis but is never considered valid and cannot be restored.

## Fixture acceptance covered by Phase 6-B1

The fixture suite covers two legacy workspaces, a duplicate isolated Archive UUID with missing raw, Registry and Novel metadata, separate internal Archive stores and raw, sidecar capture, SQLite integrity/FK and schema inspection, raw hash tampering, draft lineage, migration 005 ledger preservation, symlink/path traversal behavior, existing destinations, capacity failure, backup and restore interruption/retry, idempotent reruns, partial states, and CLI inventory/dry-run/backup/verify/restore. Source and fixture paths are temporary and anonymized. Symlink creation may be skipped by the host if Windows does not grant symlink creation; the safe-path traversal check still runs.

No real data root was selected or copied for this phase. No service was stopped or restarted. No real backup, stage restore, migration, cutover, routing change, or production setting change was performed.
