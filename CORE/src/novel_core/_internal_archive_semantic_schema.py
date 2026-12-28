"""Schema v1 for the dedicated semantic task and immutable result store."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from novel_core._internal_archive_semantic_models import (
    SEMANTIC_SCHEMA_VERSION,
    SemanticStoreSchemaError,
)

_TABLE_COLUMNS = {
    "semantic_workspace_metadata": {"singleton", "workspace_id", "created_at"},
    "semantic_tasks": {
        "task_id",
        "workspace_id",
        "project_uuid",
        "classification_run_id",
        "subject_key",
        "task_fingerprint",
        "agent_profile",
        "rubric_version",
        "contract_version",
        "context_window",
        "input_json",
        "created_at",
    },
    "semantic_task_context": {
        "task_id",
        "position",
        "relation",
        "parse_run_id",
        "post_ordinal",
        "missing",
        "body_state",
        "body_sha256",
        "body_utf8_bytes",
        "body_char_count",
        "metadata_json",
    },
    "semantic_results": {
        "result_id",
        "task_id",
        "project_uuid",
        "classification_run_id",
        "task_fingerprint",
        "result_fingerprint",
        "revision",
        "work_belonging",
        "work_reason",
        "post_kind",
        "kind_reason",
        "evidence_json",
        "confidence",
        "hold_reason",
        "actor_label",
        "agent_profile",
        "provider",
        "model",
        "rubric_version",
        "created_at",
    },
}
_IMMUTABLE_TRIGGERS = {
    "semantic_tasks_immutable_update",
    "semantic_tasks_immutable_delete",
    "semantic_task_context_immutable_update",
    "semantic_task_context_immutable_delete",
    "semantic_results_immutable_update",
    "semantic_results_immutable_delete",
}


def create_schema(connection: sqlite3.Connection, workspace_id: str) -> None:
    connection.execute(
        """CREATE TABLE semantic_workspace_metadata (
               singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
               workspace_id TEXT NOT NULL,
               created_at TEXT NOT NULL
           )"""
    )
    connection.execute(
        "INSERT INTO semantic_workspace_metadata VALUES (1, ?, ?)",
        (workspace_id, datetime.now(UTC).isoformat(timespec="seconds")),
    )
    connection.execute(
        """CREATE TABLE semantic_tasks (
               task_id INTEGER PRIMARY KEY,
               workspace_id TEXT NOT NULL,
               project_uuid TEXT NOT NULL,
               classification_run_id TEXT NOT NULL,
               subject_key TEXT NOT NULL,
               task_fingerprint TEXT NOT NULL UNIQUE CHECK (
                   length(task_fingerprint) = 64
               ),
               agent_profile TEXT NOT NULL,
               rubric_version TEXT NOT NULL,
               contract_version TEXT NOT NULL,
               context_window INTEGER NOT NULL CHECK (context_window BETWEEN 0 AND 5),
               input_json TEXT NOT NULL,
               created_at TEXT NOT NULL,
               UNIQUE (
                   project_uuid, classification_run_id, subject_key, task_fingerprint
               )
           )"""
    )
    connection.execute(
        """CREATE TABLE semantic_task_context (
               task_id INTEGER NOT NULL REFERENCES semantic_tasks(task_id),
               position INTEGER NOT NULL CHECK (position >= 0),
               relation TEXT NOT NULL CHECK (relation IN ('before', 'target', 'after')),
               parse_run_id TEXT NOT NULL CHECK (length(parse_run_id) = 64),
               post_ordinal INTEGER NOT NULL CHECK (post_ordinal > 0),
               missing INTEGER NOT NULL CHECK (missing IN (0, 1)),
               body_state TEXT NOT NULL,
               body_sha256 TEXT,
               body_utf8_bytes INTEGER,
               body_char_count INTEGER,
               metadata_json TEXT NOT NULL,
               PRIMARY KEY (task_id, position)
           )"""
    )
    connection.execute(
        """CREATE TABLE semantic_results (
               result_id INTEGER PRIMARY KEY,
               task_id INTEGER NOT NULL REFERENCES semantic_tasks(task_id),
               project_uuid TEXT NOT NULL,
               classification_run_id TEXT NOT NULL,
               task_fingerprint TEXT NOT NULL CHECK (length(task_fingerprint) = 64),
               result_fingerprint TEXT NOT NULL CHECK (length(result_fingerprint) = 64),
               revision INTEGER NOT NULL CHECK (revision > 0),
               work_belonging TEXT NOT NULL CHECK (
                   work_belonging IN ('target', 'other_work', 'unrelated', 'unknown')
               ),
               work_reason TEXT NOT NULL,
               post_kind TEXT NOT NULL CHECK (
                   post_kind IN (
                       'main', 'title', 'bonus', 'correction', 'setting',
                       'notice', 'chat', 'reader', 'unknown'
                   )
               ),
               kind_reason TEXT NOT NULL,
               evidence_json TEXT NOT NULL,
               confidence TEXT CHECK (
                   confidence IS NULL OR confidence IN ('high', 'medium', 'low')
               ),
               hold_reason TEXT,
               actor_label TEXT NOT NULL,
               agent_profile TEXT NOT NULL,
               provider TEXT,
               model TEXT,
               rubric_version TEXT NOT NULL,
               created_at TEXT NOT NULL,
               UNIQUE (task_id, result_fingerprint),
               UNIQUE (task_id, revision)
           )"""
    )
    connection.execute(
        "CREATE INDEX semantic_tasks_run_idx "
        "ON semantic_tasks (project_uuid, classification_run_id, task_id)"
    )
    connection.execute(
        "CREATE INDEX semantic_results_run_idx "
        "ON semantic_results (project_uuid, classification_run_id, result_id)"
    )
    for table in ("semantic_tasks", "semantic_task_context", "semantic_results"):
        connection.execute(
            f"""CREATE TRIGGER {table}_immutable_update BEFORE UPDATE ON {table}
                BEGIN SELECT RAISE(ABORT, 'semantic records are immutable'); END"""
        )
        connection.execute(
            f"""CREATE TRIGGER {table}_immutable_delete BEFORE DELETE ON {table}
                BEGIN SELECT RAISE(ABORT, 'semantic records are immutable'); END"""
        )
    connection.execute(f"PRAGMA user_version = {SEMANTIC_SCHEMA_VERSION}")


def validate_schema(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None or int(version[0]) != SEMANTIC_SCHEMA_VERSION:
        raise SemanticStoreSchemaError("semantic task schema is unsupported")
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    if tables != set(_TABLE_COLUMNS):
        raise SemanticStoreSchemaError("semantic task tables are unsupported")
    for table, expected in _TABLE_COLUMNS.items():
        actual = {
            str(row["name"])
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if actual != expected:
            raise SemanticStoreSchemaError(
                f"semantic task table {table} is unsupported"
            )
    triggers = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()
    }
    if not _IMMUTABLE_TRIGGERS.issubset(triggers):
        raise SemanticStoreSchemaError(
            "semantic task immutability triggers are missing"
        )
