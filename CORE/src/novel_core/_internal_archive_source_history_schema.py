"""Schema objects for immutable preserved AAArchive source history."""

from __future__ import annotations

import sqlite3

_HISTORY_COLUMNS = {
    "legacy_source_history_batches": {
        "archive_workspace_id",
        "archive_project_uuid",
        "backup_set_id",
        "source_database_sha256",
        "binding_sha256",
        "seed_count",
        "fetch_count",
        "created_at",
    },
    "legacy_source_seeds": {
        "archive_workspace_id",
        "project_id",
        "id",
        "backup_set_id",
        "source_row_sha256",
        "url",
        "kind",
        "created_at",
        "source_id",
    },
    "legacy_fetch_records": {
        "archive_workspace_id",
        "project_id",
        "id",
        "backup_set_id",
        "source_row_sha256",
        "source_kind",
        "requested_url",
        "final_url",
        "import_name",
        "started_at",
        "finished_at",
        "http_status",
        "content_type",
        "charset_hint",
        "artifact_sha256",
        "status",
        "error_kind",
        "error_message",
        "source_id",
        "capture_id",
    },
}
_HISTORY_TRIGGERS = {
    f"immutable_{table}_{action}"
    for table in _HISTORY_COLUMNS
    for action in ("update", "delete")
}


def create_legacy_source_history_schema(connection: sqlite3.Connection) -> None:
    connection.execute(
        """CREATE TABLE IF NOT EXISTS legacy_source_history_batches (
               archive_workspace_id TEXT NOT NULL,
               archive_project_uuid TEXT NOT NULL,
               backup_set_id TEXT NOT NULL,
               source_database_sha256 TEXT NOT NULL,
               binding_sha256 TEXT NOT NULL,
               seed_count INTEGER NOT NULL CHECK (seed_count >= 0),
               fetch_count INTEGER NOT NULL CHECK (fetch_count >= 0),
               created_at TEXT NOT NULL,
               PRIMARY KEY (
                   archive_workspace_id, archive_project_uuid, backup_set_id
               )
           )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS legacy_source_seeds (
               archive_workspace_id TEXT NOT NULL,
               project_id TEXT NOT NULL,
               id INTEGER NOT NULL CHECK (id > 0),
               backup_set_id TEXT NOT NULL,
               source_row_sha256 TEXT NOT NULL CHECK (
                   length(source_row_sha256) = 64
                   AND source_row_sha256 NOT GLOB '*[^0-9a-f]*'
               ),
               url TEXT NOT NULL,
               kind TEXT NOT NULL,
               created_at TEXT NOT NULL,
               source_id TEXT REFERENCES sources(source_id),
               PRIMARY KEY (archive_workspace_id, project_id, id)
           )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS legacy_fetch_records (
               archive_workspace_id TEXT NOT NULL,
               project_id TEXT NOT NULL,
               id INTEGER NOT NULL CHECK (id > 0),
               backup_set_id TEXT NOT NULL,
               source_row_sha256 TEXT NOT NULL CHECK (
                   length(source_row_sha256) = 64
                   AND source_row_sha256 NOT GLOB '*[^0-9a-f]*'
               ),
               source_kind TEXT NOT NULL,
               requested_url TEXT,
               final_url TEXT,
               import_name TEXT,
               started_at TEXT NOT NULL,
               finished_at TEXT NOT NULL,
               http_status INTEGER,
               content_type TEXT,
               charset_hint TEXT,
               artifact_sha256 TEXT REFERENCES raw_artifacts(sha256),
               status TEXT NOT NULL CHECK (status IN ('succeeded', 'failed')),
               error_kind TEXT,
               error_message TEXT,
               source_id TEXT REFERENCES sources(source_id),
               capture_id INTEGER REFERENCES source_captures(capture_id),
               CHECK (
                   (status = 'succeeded' AND artifact_sha256 IS NOT NULL
                    AND error_kind IS NULL AND error_message IS NULL)
                   OR (status = 'failed' AND artifact_sha256 IS NULL
                       AND error_kind IS NOT NULL)
               ),
               CHECK (capture_id IS NULL OR source_id IS NOT NULL),
               PRIMARY KEY (archive_workspace_id, project_id, id)
           )"""
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS legacy_source_seeds_project_order "
        "ON legacy_source_seeds (archive_workspace_id, project_id, id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS legacy_fetch_records_project_order "
        "ON legacy_fetch_records (archive_workspace_id, project_id, id)"
    )
    for table in _HISTORY_COLUMNS:
        for action in ("UPDATE", "DELETE"):
            trigger = f"immutable_{table}_{action.lower()}"
            connection.execute(
                f"""CREATE TRIGGER IF NOT EXISTS {trigger}
                    BEFORE {action} ON {table}
                    BEGIN
                        SELECT RAISE(ABORT, 'legacy source history is immutable');
                    END"""
            )


def legacy_source_history_schema_is_valid(
    connection: sqlite3.Connection,
) -> bool:
    for table, expected_columns in _HISTORY_COLUMNS.items():
        actual_columns = {
            str(row["name"])
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if actual_columns != expected_columns:
            return False
    actual_triggers = {
        str(row["name"])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()
    }
    return _HISTORY_TRIGGERS <= actual_triggers
