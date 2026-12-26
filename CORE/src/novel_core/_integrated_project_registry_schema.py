from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 1
_EXPECTED_COLUMNS: dict[str, tuple[str, ...]] = {
    "archive_project_links": (
        "integrated_project_id",
        "workspace_id",
        "archive_project_uuid",
    ),
    "archive_workspaces": ("workspace_id", "root_path"),
    "integrated_projects": (
        "integrated_project_id",
        "created_at",
        "updated_at",
    ),
    "novel_project_links": ("integrated_project_id", "novel_slug"),
}


def schema_version(connection: sqlite3.Connection) -> int:
    row = connection.execute("PRAGMA user_version").fetchone()
    return int(row[0])


def has_user_schema_objects(connection: sqlite3.Connection) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master "
        "WHERE type IN ('table', 'view', 'trigger', 'index') "
        "AND name NOT LIKE 'sqlite_%' LIMIT 1"
    ).fetchone()
    return row is not None


def schema_validation_error(connection: sqlite3.Connection) -> str | None:
    actual_tables = {
        str(row["name"])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    if actual_tables != set(_EXPECTED_COLUMNS):
        return f"registry tables do not match schema version {SCHEMA_VERSION}"

    for table_name, expected_columns in _EXPECTED_COLUMNS.items():
        rows = connection.execute(f"PRAGMA table_info({table_name})").fetchall()
        actual_columns = tuple(str(row["name"]) for row in rows)
        if actual_columns != expected_columns:
            return (
                f"registry table {table_name} does not match "
                f"schema version {SCHEMA_VERSION}"
            )
    return None


def create_schema(connection: sqlite3.Connection) -> None:
    connection.execute(
        """CREATE TABLE integrated_projects (
            integrated_project_id TEXT PRIMARY KEY NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    connection.execute(
        """CREATE TABLE archive_workspaces (
            workspace_id TEXT PRIMARY KEY NOT NULL,
            root_path TEXT NOT NULL UNIQUE
        )"""
    )
    connection.execute(
        """CREATE TABLE archive_project_links (
            integrated_project_id TEXT PRIMARY KEY NOT NULL
                REFERENCES integrated_projects(integrated_project_id)
                ON DELETE CASCADE,
            workspace_id TEXT NOT NULL
                REFERENCES archive_workspaces(workspace_id)
                ON DELETE RESTRICT,
            archive_project_uuid TEXT NOT NULL,
            UNIQUE(workspace_id, archive_project_uuid)
        )"""
    )
    connection.execute(
        """CREATE TABLE novel_project_links (
            integrated_project_id TEXT PRIMARY KEY NOT NULL
                REFERENCES integrated_projects(integrated_project_id)
                ON DELETE CASCADE,
            novel_slug TEXT NOT NULL UNIQUE
        )"""
    )
