"""Schema v1 for immutable, fingerprinted episode restore revisions."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

SCHEMA_VERSION = 1


def create_schema(connection: sqlite3.Connection, workspace_id: str) -> None:
    connection.execute(
        """CREATE TABLE episode_restore_workspace_metadata (
               singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
               workspace_id TEXT NOT NULL,
               schema_version INTEGER NOT NULL CHECK (schema_version = 1),
               created_at TEXT NOT NULL
           )"""
    )
    connection.execute(
        "INSERT INTO episode_restore_workspace_metadata VALUES (1, ?, 1, ?)",
        (workspace_id, datetime.now(UTC).isoformat(timespec="seconds")),
    )
    connection.execute(
        """CREATE TABLE episode_restore_revisions (
               restore_id TEXT NOT NULL CHECK (
                   length(restore_id) = 64 AND restore_id NOT GLOB '*[^0-9a-f]*'
               ),
               revision INTEGER NOT NULL CHECK (revision > 0),
               input_fingerprint TEXT NOT NULL UNIQUE CHECK (
                   length(input_fingerprint) = 64
                   AND input_fingerprint NOT GLOB '*[^0-9a-f]*'
               ),
               workspace_id TEXT NOT NULL,
               project_uuid TEXT NOT NULL,
               curation_id TEXT NOT NULL CHECK (
                   length(curation_id) = 64 AND curation_id NOT GLOB '*[^0-9a-f]*'
               ),
               snapshot_id INTEGER NOT NULL CHECK (snapshot_id > 0),
               snapshot_fingerprint TEXT NOT NULL CHECK (
                   length(snapshot_fingerprint) = 64
                   AND snapshot_fingerprint NOT GLOB '*[^0-9a-f]*'
               ),
               curation_revision INTEGER NOT NULL CHECK (curation_revision >= 0),
               manual_match_revision INTEGER NOT NULL CHECK (
                   manual_match_revision >= 0
               ),
               configuration_json TEXT NOT NULL CHECK (json_valid(configuration_json)),
               documents_json TEXT NOT NULL CHECK (json_valid(documents_json)),
               created_at TEXT NOT NULL,
               PRIMARY KEY (restore_id, revision)
           )"""
    )
    connection.execute(
        """CREATE TRIGGER episode_restore_revisions_no_update
           BEFORE UPDATE ON episode_restore_revisions
           BEGIN
               SELECT RAISE(ABORT, 'episode restore revisions are immutable');
           END"""
    )
    connection.execute(
        """CREATE TRIGGER episode_restore_revisions_no_delete
           BEFORE DELETE ON episode_restore_revisions
           BEGIN
               SELECT RAISE(ABORT, 'episode restore revisions are immutable');
           END"""
    )
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def validate_schema(connection: sqlite3.Connection, workspace_id: str) -> None:
    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if version != SCHEMA_VERSION:
        raise sqlite3.DatabaseError("unknown episode restore schema version")
    row = connection.execute(
        "SELECT workspace_id, schema_version "
        "FROM episode_restore_workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if (
        row is None
        or str(row["workspace_id"]) != workspace_id
        or int(row["schema_version"]) != SCHEMA_VERSION
    ):
        raise sqlite3.DatabaseError("episode restore metadata is invalid")
    required = {
        "restore_id",
        "revision",
        "input_fingerprint",
        "workspace_id",
        "project_uuid",
        "curation_id",
        "snapshot_id",
        "snapshot_fingerprint",
        "curation_revision",
        "manual_match_revision",
        "configuration_json",
        "documents_json",
        "created_at",
    }
    columns = {
        str(column["name"])
        for column in connection.execute(
            "PRAGMA table_info(episode_restore_revisions)"
        ).fetchall()
    }
    if columns != required:
        raise sqlite3.DatabaseError("episode restore table shape is invalid")
