"""Schema v1 for scoped curation decisions and frozen snapshots."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from novel_core._internal_archive_curation_models import (
    SEMANTIC_CURATION_SCHEMA_VERSION,
    CurationStoreSchemaError,
)

_TABLE_COLUMNS = {
    "curation_workspace_metadata": {"singleton", "workspace_id", "created_at"},
    "curation_runs": {
        "curation_id",
        "workspace_id",
        "project_uuid",
        "classification_run_id",
        "classification_status",
        "article_coverage",
        "input_fingerprint",
        "created_at",
    },
    "curation_candidates": {
        "curation_id",
        "subject_key",
        "actor_status",
        "actor_reason",
        "listing_status",
        "listing_reason",
        "proposal",
        "proposal_reason",
        "semantic_work_belonging",
        "semantic_post_kind",
        "semantic_task_id",
        "semantic_result_id",
        "semantic_result_revision",
        "semantic_result_fingerprint",
        "semantic_work_reason",
        "semantic_kind_reason",
        "semantic_hold_reason",
        "semantic_evidence_json",
        "observations_json",
    },
    "curation_listings": {
        "curation_id",
        "article_parse_run_id",
        "article_post_ordinal",
        "resolution",
        "reason",
        "subject_key",
    },
    "curation_match_candidates": {
        "curation_id",
        "article_parse_run_id",
        "article_post_ordinal",
        "candidate_ordinal",
        "subject_key",
        "mechanical_status",
    },
    "curation_revisions": {
        "curation_id",
        "revision",
        "request_fingerprint",
        "actor_label",
        "operation_count",
        "created_at",
    },
    "curation_decisions": {
        "curation_id",
        "subject_key",
        "revision",
        "decision",
        "reason",
        "evidence_json",
        "actor_label",
        "created_at",
    },
    "manual_match_revisions": {
        "curation_id",
        "revision",
        "request_fingerprint",
        "actor_label",
        "operation_count",
        "created_at",
    },
    "manual_match_decisions": {
        "curation_id",
        "article_parse_run_id",
        "article_post_ordinal",
        "candidate_ordinal",
        "subject_key",
        "revision",
        "batch_revision",
        "decision",
        "reason",
        "evidence_json",
        "actor_label",
        "created_at",
    },
    "curation_snapshots": {
        "snapshot_id",
        "curation_id",
        "curation_revision",
        "fingerprint",
        "complete",
        "counts_json",
        "created_at",
    },
    "curation_snapshot_items": {
        "snapshot_id",
        "curation_id",
        "ordinal",
        "subject_key",
        "decision_revision",
        "decision_reason",
        "decision_evidence_json",
        "observations_json",
        "semantic_task_id",
        "semantic_result_id",
        "semantic_result_revision",
        "semantic_result_fingerprint",
    },
}
_IMMUTABLE_TABLES = (
    "curation_runs",
    "curation_candidates",
    "curation_listings",
    "curation_match_candidates",
    "curation_revisions",
    "curation_decisions",
    "manual_match_revisions",
    "manual_match_decisions",
    "curation_snapshots",
    "curation_snapshot_items",
)


def create_schema(connection: sqlite3.Connection, workspace_id: str) -> None:
    connection.execute(
        """CREATE TABLE curation_workspace_metadata (
               singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
               workspace_id TEXT NOT NULL,
               created_at TEXT NOT NULL
           )"""
    )
    connection.execute(
        "INSERT INTO curation_workspace_metadata VALUES (1, ?, ?)",
        (workspace_id, datetime.now(UTC).isoformat(timespec="seconds")),
    )
    connection.execute(
        """CREATE TABLE curation_runs (
               curation_id TEXT PRIMARY KEY CHECK (length(curation_id) = 64),
               workspace_id TEXT NOT NULL,
               project_uuid TEXT NOT NULL,
               classification_run_id TEXT NOT NULL CHECK (
                   length(classification_run_id) = 64
               ),
               classification_status TEXT NOT NULL CHECK (
                   classification_status IN ('succeeded', 'partial')
               ),
               article_coverage TEXT NOT NULL CHECK (
                   article_coverage IN ('complete', 'partial', 'unknown')
               ),
               input_fingerprint TEXT NOT NULL UNIQUE CHECK (
                   length(input_fingerprint) = 64
               ),
               created_at TEXT NOT NULL,
               UNIQUE (curation_id, project_uuid, classification_run_id)
           )"""
    )
    connection.execute(
        """CREATE TABLE curation_candidates (
               curation_id TEXT NOT NULL REFERENCES curation_runs(curation_id),
               subject_key TEXT NOT NULL,
               actor_status TEXT NOT NULL CHECK (
                   actor_status IN ('target_author', 'other_author', 'unknown')
               ),
               actor_reason TEXT NOT NULL,
               listing_status TEXT NOT NULL CHECK (
                   listing_status IN ('listed', 'not_listed', 'unknown')
               ),
               listing_reason TEXT NOT NULL,
               proposal TEXT NOT NULL CHECK (
                   proposal IN ('adopt', 'exclude', 'hold', 'undecided')
               ),
               proposal_reason TEXT NOT NULL,
               semantic_work_belonging TEXT CHECK (
                   semantic_work_belonging IS NULL OR semantic_work_belonging IN (
                       'target', 'other_work', 'unrelated', 'unknown'
                   )
               ),
               semantic_post_kind TEXT CHECK (
                   semantic_post_kind IS NULL OR semantic_post_kind IN (
                       'main', 'title', 'bonus', 'correction', 'setting',
                       'notice', 'chat', 'reader', 'unknown'
                   )
               ),
               semantic_task_id INTEGER,
               semantic_result_id INTEGER,
               semantic_result_revision INTEGER,
               semantic_result_fingerprint TEXT,
               semantic_work_reason TEXT,
               semantic_kind_reason TEXT,
               semantic_hold_reason TEXT,
               semantic_evidence_json TEXT NOT NULL,
               observations_json TEXT NOT NULL,
               PRIMARY KEY (curation_id, subject_key),
               CHECK (
                   (semantic_task_id IS NULL AND semantic_result_id IS NULL
                    AND semantic_result_revision IS NULL
                    AND semantic_result_fingerprint IS NULL)
                   OR
                   (semantic_task_id > 0 AND semantic_result_id > 0
                    AND semantic_result_revision > 0
                    AND length(semantic_result_fingerprint) = 64)
               )
           )"""
    )
    connection.execute(
        """CREATE TABLE curation_listings (
               curation_id TEXT NOT NULL REFERENCES curation_runs(curation_id),
               article_parse_run_id TEXT NOT NULL CHECK (
                   length(article_parse_run_id) = 64
               ),
               article_post_ordinal INTEGER NOT NULL CHECK (article_post_ordinal > 0),
               resolution TEXT NOT NULL CHECK (resolution IN ('linked', 'held')),
               reason TEXT NOT NULL,
               subject_key TEXT,
               PRIMARY KEY (curation_id, article_parse_run_id, article_post_ordinal),
               FOREIGN KEY (curation_id, subject_key)
                   REFERENCES curation_candidates(curation_id, subject_key)
           )"""
    )
    connection.execute(
        """CREATE TABLE curation_match_candidates (
               curation_id TEXT NOT NULL,
               article_parse_run_id TEXT NOT NULL,
               article_post_ordinal INTEGER NOT NULL,
               candidate_ordinal INTEGER NOT NULL CHECK (candidate_ordinal > 0),
               subject_key TEXT NOT NULL,
               mechanical_status TEXT NOT NULL CHECK (
                   mechanical_status IN (
                       'matched', 'ambiguous', 'conflict', 'unmatched'
                   )
               ),
               PRIMARY KEY (
                   curation_id, article_parse_run_id, article_post_ordinal,
                   candidate_ordinal
               ),
               UNIQUE (
                   curation_id, article_parse_run_id, article_post_ordinal,
                   candidate_ordinal, subject_key
               ),
               FOREIGN KEY (curation_id, article_parse_run_id, article_post_ordinal)
                   REFERENCES curation_listings(
                       curation_id, article_parse_run_id, article_post_ordinal
                   ),
               FOREIGN KEY (curation_id, subject_key)
                   REFERENCES curation_candidates(curation_id, subject_key)
           )"""
    )
    connection.execute(
        """CREATE TABLE curation_revisions (
               curation_id TEXT NOT NULL REFERENCES curation_runs(curation_id),
               revision INTEGER NOT NULL CHECK (revision > 0),
               request_fingerprint TEXT NOT NULL CHECK (
                   length(request_fingerprint) = 64
               ),
               actor_label TEXT NOT NULL,
               operation_count INTEGER NOT NULL CHECK (operation_count > 0),
               created_at TEXT NOT NULL,
               PRIMARY KEY (curation_id, revision),
               UNIQUE (curation_id, request_fingerprint)
           )"""
    )
    connection.execute(
        """CREATE TABLE curation_decisions (
               curation_id TEXT NOT NULL,
               subject_key TEXT NOT NULL,
               revision INTEGER NOT NULL,
               decision TEXT NOT NULL CHECK (
                   decision IN ('adopt', 'exclude', 'hold', 'undecided')
               ),
               reason TEXT NOT NULL,
               evidence_json TEXT NOT NULL,
               actor_label TEXT NOT NULL,
               created_at TEXT NOT NULL,
               PRIMARY KEY (curation_id, subject_key, revision),
               FOREIGN KEY (curation_id, subject_key)
                   REFERENCES curation_candidates(curation_id, subject_key),
               FOREIGN KEY (curation_id, revision)
                   REFERENCES curation_revisions(curation_id, revision)
           )"""
    )
    connection.execute(
        """CREATE TABLE manual_match_revisions (
               curation_id TEXT NOT NULL REFERENCES curation_runs(curation_id),
               revision INTEGER NOT NULL CHECK (revision > 0),
               request_fingerprint TEXT NOT NULL CHECK (
                   length(request_fingerprint) = 64
               ),
               actor_label TEXT NOT NULL,
               operation_count INTEGER NOT NULL CHECK (operation_count > 0),
               created_at TEXT NOT NULL,
               PRIMARY KEY (curation_id, revision),
               UNIQUE (curation_id, request_fingerprint)
           )"""
    )
    connection.execute(
        """CREATE TABLE manual_match_decisions (
               curation_id TEXT NOT NULL,
               article_parse_run_id TEXT NOT NULL,
               article_post_ordinal INTEGER NOT NULL,
               candidate_ordinal INTEGER NOT NULL,
               subject_key TEXT NOT NULL,
               revision INTEGER NOT NULL CHECK (revision > 0),
               batch_revision INTEGER NOT NULL,
               decision TEXT NOT NULL CHECK (decision IN ('adopt', 'reject', 'hold')),
               reason TEXT NOT NULL,
               evidence_json TEXT NOT NULL,
               actor_label TEXT NOT NULL,
               created_at TEXT NOT NULL,
               PRIMARY KEY (
                   curation_id, article_parse_run_id, article_post_ordinal,
                   candidate_ordinal, revision
               ),
               FOREIGN KEY (
                   curation_id, article_parse_run_id, article_post_ordinal,
                   candidate_ordinal, subject_key
               ) REFERENCES curation_match_candidates(
                   curation_id, article_parse_run_id, article_post_ordinal,
                   candidate_ordinal, subject_key
               ),
               FOREIGN KEY (curation_id, batch_revision)
                   REFERENCES manual_match_revisions(curation_id, revision)
           )"""
    )
    connection.execute(
        """CREATE TABLE curation_snapshots (
               snapshot_id INTEGER PRIMARY KEY,
               curation_id TEXT NOT NULL REFERENCES curation_runs(curation_id),
               curation_revision INTEGER NOT NULL CHECK (curation_revision >= 0),
               fingerprint TEXT NOT NULL UNIQUE CHECK (length(fingerprint) = 64),
               complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
               counts_json TEXT NOT NULL,
               created_at TEXT NOT NULL,
               UNIQUE (snapshot_id, curation_id)
           )"""
    )
    connection.execute(
        """CREATE TABLE curation_snapshot_items (
               snapshot_id INTEGER NOT NULL,
               curation_id TEXT NOT NULL,
               ordinal INTEGER NOT NULL CHECK (ordinal > 0),
               subject_key TEXT NOT NULL,
               decision_revision INTEGER NOT NULL,
               decision_reason TEXT NOT NULL,
               decision_evidence_json TEXT NOT NULL,
               observations_json TEXT NOT NULL,
               semantic_task_id INTEGER,
               semantic_result_id INTEGER,
               semantic_result_revision INTEGER,
               semantic_result_fingerprint TEXT,
               PRIMARY KEY (snapshot_id, ordinal),
               UNIQUE (snapshot_id, subject_key),
               FOREIGN KEY (snapshot_id, curation_id)
                   REFERENCES curation_snapshots(snapshot_id, curation_id),
               FOREIGN KEY (curation_id, subject_key, decision_revision)
                   REFERENCES curation_decisions(curation_id, subject_key, revision),
               FOREIGN KEY (curation_id, subject_key)
                   REFERENCES curation_candidates(curation_id, subject_key)
           )"""
    )
    connection.execute(
        "CREATE INDEX curation_decisions_latest_idx "
        "ON curation_decisions (curation_id, subject_key, revision DESC)"
    )
    connection.execute(
        "CREATE INDEX manual_match_decisions_latest_idx "
        "ON manual_match_decisions (curation_id, article_parse_run_id, "
        "article_post_ordinal, candidate_ordinal, revision DESC)"
    )
    for table in _IMMUTABLE_TABLES:
        connection.execute(
            f"""CREATE TRIGGER {table}_immutable_update BEFORE UPDATE ON {table}
                BEGIN SELECT RAISE(ABORT, 'curation records are immutable'); END"""
        )
        connection.execute(
            f"""CREATE TRIGGER {table}_immutable_delete BEFORE DELETE ON {table}
                BEGIN SELECT RAISE(ABORT, 'curation records are immutable'); END"""
        )
    connection.execute(f"PRAGMA user_version = {SEMANTIC_CURATION_SCHEMA_VERSION}")


def validate_schema(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None or int(version[0]) != SEMANTIC_CURATION_SCHEMA_VERSION:
        raise CurationStoreSchemaError("curation store schema is unsupported")
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    if tables != set(_TABLE_COLUMNS):
        raise CurationStoreSchemaError("curation store tables are incomplete")
    for table, expected_columns in _TABLE_COLUMNS.items():
        rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
        if {str(row[1]) for row in rows} != expected_columns:
            raise CurationStoreSchemaError(
                f"curation store table is incomplete: {table}"
            )
    triggers = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()
    }
    expected_triggers = {
        f"{table}_immutable_{operation}"
        for table in _IMMUTABLE_TABLES
        for operation in ("update", "delete")
    }
    if triggers != expected_triggers:
        raise CurationStoreSchemaError("curation store immutability is incomplete")
