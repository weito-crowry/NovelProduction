# NovelProduction Integrated Registry Phase 2-A Specification

Date: 2026-12-26
Status: Approved implementation specification for TaskHub #910
Basis: accepted integration ADR `2026-12-26-novelproduction-aaarchive-integration-architecture-design.md`

## Scope

Phase 2-A implements only the independent CORE persistence layer for the
integrated project registry. The database is always derived from `data_root`
as `.registry/registry.sqlite3`. It does not modify or replace
`API/src/novel_api/project_registry.py`, and it does not open Archive
`archive.sqlite3` files or Novel `story.db` files.

This phase does not add a route, MCP tool, GUI, service authorization, live
workspace discovery, existence checks for registered roots, import/migration
of existing project data, unlink/delete, or slug rename behavior. The
persistence layer validates path and identity formats only. Root authorization
and existence checks belong to the Phase 2-B/C service boundary.

## Schema and initialization

The registry uses SQLite `PRAGMA user_version = 1` as its independent schema
version. It does not call the Novel story database migration runner.

| Table | Columns and constraints |
| --- | --- |
| `integrated_projects` | `integrated_project_id` canonical UUID primary key; `created_at`; `updated_at` (UTC text) |
| `archive_workspaces` | `workspace_id` canonical UUID primary key; normalized absolute `root_path`, unique |
| `archive_project_links` | `integrated_project_id` primary key and FK; `workspace_id` FK; `archive_project_uuid`; unique `(workspace_id, archive_project_uuid)` |
| `novel_project_links` | `integrated_project_id` primary key and FK; `novel_slug`, unique |

Each connection enables foreign keys and a five-second SQLite busy timeout.
Writes use `BEGIN IMMEDIATE`; all connections close after each operation.
Initialization is explicit and repeatable. Schema DDL and `user_version` are
committed in one transaction. An unknown version or an unversioned database
with user schema objects is rejected without being rewritten. Only
initialization may create the registry directory or database file.

Archive and Novel links are each one-to-one with an integrated identity. An
identity can have an Archive link, a Novel link, or both. Public operations
never publish an identity without either link.

## Identity and path rules

- Integrated, workspace, and Archive project UUIDs must be lowercase canonical
  UUID strings. New integrated and workspace identifiers are UUID4 values.
- Novel slugs use the existing API project slug rule: one to 64 lowercase ASCII
  letters/digits with internal hyphens only; first and last characters are
  alphanumeric.
- A workspace root is converted to a normalized absolute path with the host
  OS path rules. Windows path comparison is case-insensitive through
  `os.path.normcase`; POSIX comparison preserves case. No filesystem lookup,
  symlink resolution, or workspace discovery occurs.
- Registering the same normalized root returns its existing workspace ID.
  `move_workspace(workspace_id, new_root)` is the only path-change operation;
  it retains the workspace ID and rejects a path owned by another workspace.
  Runtime `root_id` values are not stored.

## Public operations

- `register_project` atomically creates an Archive-only, Novel-only, or
  combined identity. Repeating an existing exact reference request returns its
  current integrated identity. A request that would add a missing side to an
  existing identity conflicts; callers must use the explicit attach operation.
- `attach_archive` and `attach_novel` add one side to an existing identity.
  Repeating the same attachment is idempotent and leaves `updated_at`
  unchanged. A different existing side or a reference claimed by another
  identity raises a domain conflict. Any failed attachment rolls back.
- `get`, deterministic `list`, `find_by_archive(workspace_id, archive_uuid)`,
  and `find_by_novel(slug)` read persisted entries.
- All SQL values are parameterized. Uniqueness conflicts never merge or
  reassign identities.

## Verification

Tests use temporary data roots only. They cover explicit/idempotent
initialization, unknown schema rejection, both one-sided and combined entries,
UUID and slug validation, composite and Novel uniqueness, same Archive UUID in
different workspaces, restart persistence, path normalization and move
collisions, explicit/idempotent attach, rollback, concurrent registration,
foreign-key activation, fixed database path, and preservation of sentinel
Archive/story DB files. Existing API ProjectRegistry tests provide the
non-regression check for directory discovery and `story.db`/`project.json`
management.
