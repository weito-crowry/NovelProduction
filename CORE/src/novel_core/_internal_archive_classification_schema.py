"""Schema v1 for deterministic post matching and classification snapshots."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from novel_core._internal_archive_classification_models import (
    ClassificationStoreSchemaError,
)

_SCHEMA_VERSION = 1
_TABLE_COLUMNS = {
    "classification_workspace_metadata": {
        "singleton",
        "workspace_id",
        "created_at",
    },
    "author_identities": {
        "identity_id",
        "project_uuid",
        "config_fingerprint",
        "config_json",
        "created_at",
    },
    "matching_runs": {
        "run_id",
        "workspace_id",
        "project_uuid",
        "input_fingerprint",
        "rules_version",
        "status",
        "summary_json",
        "created_at",
    },
    "matching_run_thread_inputs": {"run_id", "parse_run_id"},
    "matching_run_article_inputs": {"run_id", "parse_run_id"},
    "matching_items": {
        "run_id",
        "article_parse_run_id",
        "article_post_ordinal",
        "mechanical_status",
        "reason",
        "evidence_json",
        "candidate_count",
    },
    "matching_candidates": {
        "run_id",
        "article_parse_run_id",
        "article_post_ordinal",
        "candidate_ordinal",
        "subject_key",
        "thread_parse_run_id",
        "thread_post_ordinal",
        "mechanical_status",
        "evidence_json",
        "observations_json",
    },
    "classification_runs": {
        "run_id",
        "workspace_id",
        "project_uuid",
        "matching_run_id",
        "author_identity_id",
        "input_fingerprint",
        "rules_version",
        "article_coverage",
        "status",
        "summary_json",
        "created_at",
    },
    "classification_posts": {
        "run_id",
        "matching_run_id",
        "subject_key",
        "thread_identity_json",
        "original_number",
        "selected_parse_run_id",
        "selected_post_ordinal",
        "actor_status",
        "actor_reason",
        "listing_status",
        "listing_reason",
        "work_belonging",
        "post_kind",
        "acceptance",
        "hold_reason",
    },
    "classification_post_observations": {
        "run_id",
        "matching_run_id",
        "subject_key",
        "parse_run_id",
        "post_ordinal",
        "role",
        "reason",
    },
    "classification_listings": {
        "run_id",
        "matching_run_id",
        "article_parse_run_id",
        "article_post_ordinal",
        "resolution",
        "reason",
        "subject_key",
        "selected_candidate_ordinal",
    },
    "classification_listing_candidates": {
        "run_id",
        "matching_run_id",
        "article_parse_run_id",
        "article_post_ordinal",
        "candidate_ordinal",
        "subject_key",
        "mechanical_status",
    },
}


def create_schema(connection: sqlite3.Connection, workspace_id: str) -> None:
    connection.execute(
        """CREATE TABLE classification_workspace_metadata (
               singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
               workspace_id TEXT NOT NULL,
               created_at TEXT NOT NULL
           )"""
    )
    connection.execute(
        "INSERT INTO classification_workspace_metadata VALUES (1, ?, ?)",
        (workspace_id, datetime.now(UTC).isoformat(timespec="seconds")),
    )
    connection.execute(
        """CREATE TABLE author_identities (
               identity_id TEXT PRIMARY KEY CHECK (length(identity_id) = 64),
               project_uuid TEXT NOT NULL,
               config_fingerprint TEXT NOT NULL CHECK (
                   length(config_fingerprint) = 64
               ),
               config_json TEXT NOT NULL,
               created_at TEXT NOT NULL,
               UNIQUE (identity_id, project_uuid)
           )"""
    )
    connection.execute(
        """CREATE TABLE matching_runs (
               run_id TEXT PRIMARY KEY CHECK (length(run_id) = 64),
               workspace_id TEXT NOT NULL,
               project_uuid TEXT NOT NULL,
               input_fingerprint TEXT NOT NULL CHECK (
                   length(input_fingerprint) = 64
               ),
               rules_version TEXT NOT NULL,
               status TEXT NOT NULL CHECK (status IN ('succeeded', 'partial')),
               summary_json TEXT NOT NULL,
               created_at TEXT NOT NULL,
               UNIQUE (run_id, project_uuid, workspace_id)
           )"""
    )
    connection.execute(
        """CREATE TABLE matching_run_thread_inputs (
               run_id TEXT NOT NULL REFERENCES matching_runs(run_id),
               parse_run_id TEXT NOT NULL CHECK (length(parse_run_id) = 64),
               PRIMARY KEY (run_id, parse_run_id)
           )"""
    )
    connection.execute(
        """CREATE TABLE matching_run_article_inputs (
               run_id TEXT NOT NULL REFERENCES matching_runs(run_id),
               parse_run_id TEXT NOT NULL CHECK (length(parse_run_id) = 64),
               PRIMARY KEY (run_id, parse_run_id)
           )"""
    )
    connection.execute(
        """CREATE TABLE matching_items (
               run_id TEXT NOT NULL,
               article_parse_run_id TEXT NOT NULL,
               article_post_ordinal INTEGER NOT NULL CHECK (
                   article_post_ordinal > 0
               ),
               mechanical_status TEXT NOT NULL CHECK (
                   mechanical_status IN (
                       'matched', 'ambiguous', 'unmatched', 'conflict'
                   )
               ),
               reason TEXT NOT NULL,
               evidence_json TEXT NOT NULL,
               candidate_count INTEGER NOT NULL CHECK (candidate_count >= 0),
               PRIMARY KEY (run_id, article_parse_run_id, article_post_ordinal),
               FOREIGN KEY (run_id, article_parse_run_id)
                   REFERENCES matching_run_article_inputs(run_id, parse_run_id)
           )"""
    )
    connection.execute(
        """CREATE TABLE matching_candidates (
               run_id TEXT NOT NULL,
               article_parse_run_id TEXT NOT NULL,
               article_post_ordinal INTEGER NOT NULL,
               candidate_ordinal INTEGER NOT NULL CHECK (candidate_ordinal > 0),
               subject_key TEXT NOT NULL,
               thread_parse_run_id TEXT NOT NULL,
               thread_post_ordinal INTEGER NOT NULL CHECK (thread_post_ordinal > 0),
               mechanical_status TEXT NOT NULL CHECK (
                   mechanical_status IN ('matched', 'ambiguous', 'conflict')
               ),
               evidence_json TEXT NOT NULL,
               observations_json TEXT NOT NULL,
               PRIMARY KEY (
                   run_id, article_parse_run_id, article_post_ordinal,
                   candidate_ordinal
               ),
               FOREIGN KEY (run_id, article_parse_run_id, article_post_ordinal)
                   REFERENCES matching_items(
                       run_id, article_parse_run_id, article_post_ordinal
                   ),
               FOREIGN KEY (run_id, thread_parse_run_id)
                   REFERENCES matching_run_thread_inputs(run_id, parse_run_id)
           )"""
    )
    connection.execute(
        """CREATE TABLE classification_runs (
               run_id TEXT PRIMARY KEY CHECK (length(run_id) = 64),
               workspace_id TEXT NOT NULL,
               project_uuid TEXT NOT NULL,
               matching_run_id TEXT NOT NULL,
               author_identity_id TEXT NOT NULL,
               input_fingerprint TEXT NOT NULL CHECK (
                   length(input_fingerprint) = 64
               ),
               rules_version TEXT NOT NULL,
               article_coverage TEXT NOT NULL CHECK (
                   article_coverage IN ('complete', 'partial', 'unknown')
               ),
               status TEXT NOT NULL CHECK (status IN ('succeeded', 'partial')),
               summary_json TEXT NOT NULL,
               created_at TEXT NOT NULL,
               UNIQUE (run_id, matching_run_id),
               FOREIGN KEY (matching_run_id, project_uuid, workspace_id)
                   REFERENCES matching_runs(run_id, project_uuid, workspace_id),
               FOREIGN KEY (author_identity_id, project_uuid)
                   REFERENCES author_identities(identity_id, project_uuid)
           )"""
    )
    connection.execute(
        """CREATE TABLE classification_posts (
               run_id TEXT NOT NULL,
               matching_run_id TEXT NOT NULL,
               subject_key TEXT NOT NULL,
               thread_identity_json TEXT,
               original_number INTEGER,
               selected_parse_run_id TEXT NOT NULL,
               selected_post_ordinal INTEGER NOT NULL CHECK (
                   selected_post_ordinal > 0
               ),
               actor_status TEXT NOT NULL CHECK (
                   actor_status IN ('target_author', 'other_author', 'unknown')
               ),
               actor_reason TEXT NOT NULL,
               listing_status TEXT NOT NULL CHECK (
                   listing_status IN ('listed', 'not_listed', 'unknown')
               ),
               listing_reason TEXT NOT NULL,
               work_belonging TEXT NOT NULL CHECK (work_belonging = 'unknown'),
               post_kind TEXT NOT NULL CHECK (post_kind = 'unknown'),
               acceptance TEXT NOT NULL CHECK (acceptance = 'pending'),
               hold_reason TEXT,
               PRIMARY KEY (run_id, subject_key),
               FOREIGN KEY (run_id, matching_run_id)
                   REFERENCES classification_runs(run_id, matching_run_id),
               FOREIGN KEY (matching_run_id, selected_parse_run_id)
                   REFERENCES matching_run_thread_inputs(run_id, parse_run_id)
           )"""
    )
    connection.execute(
        """CREATE TABLE classification_post_observations (
               run_id TEXT NOT NULL,
               matching_run_id TEXT NOT NULL,
               subject_key TEXT NOT NULL,
               parse_run_id TEXT NOT NULL,
               post_ordinal INTEGER NOT NULL CHECK (post_ordinal > 0),
               role TEXT NOT NULL CHECK (
                   role IN ('selected', 'alternate', 'conflicting')
               ),
               reason TEXT NOT NULL,
               PRIMARY KEY (run_id, subject_key, parse_run_id, post_ordinal),
               FOREIGN KEY (run_id, subject_key)
                   REFERENCES classification_posts(run_id, subject_key),
               FOREIGN KEY (matching_run_id, parse_run_id)
                   REFERENCES matching_run_thread_inputs(run_id, parse_run_id)
           )"""
    )
    connection.execute(
        """CREATE TABLE classification_listings (
               run_id TEXT NOT NULL,
               matching_run_id TEXT NOT NULL,
               article_parse_run_id TEXT NOT NULL,
               article_post_ordinal INTEGER NOT NULL CHECK (
                   article_post_ordinal > 0
               ),
               resolution TEXT NOT NULL CHECK (resolution IN ('linked', 'held')),
               reason TEXT NOT NULL,
               subject_key TEXT,
               selected_candidate_ordinal INTEGER,
               PRIMARY KEY (run_id, article_parse_run_id, article_post_ordinal),
               FOREIGN KEY (run_id, matching_run_id)
                   REFERENCES classification_runs(run_id, matching_run_id),
               FOREIGN KEY (matching_run_id, article_parse_run_id, article_post_ordinal)
                   REFERENCES matching_items(
                       run_id, article_parse_run_id, article_post_ordinal
                   ),
               FOREIGN KEY (run_id, subject_key)
                   REFERENCES classification_posts(run_id, subject_key),
               FOREIGN KEY (
                   matching_run_id, article_parse_run_id, article_post_ordinal,
                   selected_candidate_ordinal
               ) REFERENCES matching_candidates(
                   run_id, article_parse_run_id, article_post_ordinal,
                   candidate_ordinal
               )
           )"""
    )
    connection.execute(
        """CREATE TABLE classification_listing_candidates (
               run_id TEXT NOT NULL,
               matching_run_id TEXT NOT NULL,
               article_parse_run_id TEXT NOT NULL,
               article_post_ordinal INTEGER NOT NULL,
               candidate_ordinal INTEGER NOT NULL CHECK (candidate_ordinal > 0),
               subject_key TEXT NOT NULL,
               mechanical_status TEXT NOT NULL CHECK (
                   mechanical_status IN ('matched', 'ambiguous', 'conflict')
               ),
               PRIMARY KEY (
                   run_id, article_parse_run_id, article_post_ordinal,
                   candidate_ordinal
               ),
               FOREIGN KEY (run_id, article_parse_run_id, article_post_ordinal)
                   REFERENCES classification_listings(
                       run_id, article_parse_run_id, article_post_ordinal
                   ),
               FOREIGN KEY (
                   matching_run_id, article_parse_run_id, article_post_ordinal,
                   candidate_ordinal
               ) REFERENCES matching_candidates(
                   run_id, article_parse_run_id, article_post_ordinal,
                   candidate_ordinal
               ),
               FOREIGN KEY (run_id, subject_key)
                   REFERENCES classification_posts(run_id, subject_key)
           )"""
    )
    connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")


def validate_schema(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None or int(version[0]) != _SCHEMA_VERSION:
        raise ClassificationStoreSchemaError(
            "internal Archive classification schema is unsupported"
        )
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    if {str(row["name"]) for row in rows} != set(_TABLE_COLUMNS):
        raise ClassificationStoreSchemaError(
            "internal Archive classification tables are unsupported"
        )
    for table, expected in _TABLE_COLUMNS.items():
        actual = {
            str(row["name"])
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if actual != expected:
            raise ClassificationStoreSchemaError(
                f"internal Archive classification table {table} is unsupported"
            )
