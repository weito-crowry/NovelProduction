# TaskHub #918 Phase 3-A: Archive Read-Only Gateway

## Contract

The API owns a small `ArchiveReadOnlyGateway` adapter that resolves a supplied
workspace path and canonical project UUID against an existing AAArchive
workspace. Its immutable allowed-root tuple is supplied explicitly by the
caller. Each configured root and requested workspace is normalized with
`Path.resolve(strict=True)`. The AAArchive contract permits the root itself
and descendants whose resolved paths remain inside that root; path traversal,
symlink, and junction targets outside the configured roots are rejected.

The adapter opens only `archive.sqlite3` with a SQLite URI using `mode=ro` and
`uri=True`. It never initializes or migrates a database, creates a missing
workspace, or accesses raw artifacts. It requires `PRAGMA user_version = 7`
and the AAArchive `projects` table definition (`id TEXT PRIMARY KEY`,
`name TEXT NOT NULL`, and `created_at TEXT NOT NULL`). The canonical project
UUID is selected from `projects.id`; a matching row is required before the
canonical workspace path and UUID are returned.

For a workspace already using WAL, SQLite may update the existing `-shm`
reader-coordination file while opening a read-only connection. Tests verify
that the main database and `-wal` bytes and mtimes remain unchanged. The
adapter does not use SQLite's `immutable=1` option because it disables locking
and change detection while another process may still update the workspace.

Missing paths/databases, disallowed roots, invalid UUIDs, missing projects,
unsupported schema, and unreadable SQLite files raise explicit domain errors.
The API keeps `app.state.integrated_project_archive_gateway` unset by default
and returns its existing 503 contract until an explicit tuple of existing
allowed roots is passed to `create_app`. No environment variable or startup
root discovery is enabled.

## Phase boundary

Phase 3-A provides only identity resolution through the read-only gateway.
Phase 3-B owns fetch and raw storage; Phase 3-C owns classification and
curation; Phase 3-D owns import/export parity. Production data migration,
source-draft references, and WebUI/MCP exposure remain in their separately
planned phases.
