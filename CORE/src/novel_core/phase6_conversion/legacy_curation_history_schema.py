"""Schema helpers for the immutable Phase 7-B4 legacy curation store."""

from __future__ import annotations

import sqlite3

from novel_core.phase6_conversion.legacy_parse_history_schema import (
    copy_legacy_table_schema,
    validate_legacy_table_definitions,
)
from novel_core.phase6_conversion.models import ConversionError

LEGACY_CURATION_HISTORY_DATABASE = "legacy-curation-history.sqlite3"
LEGACY_CURATION_HISTORY_WIP_DATABASE = "legacy-curation-history.sqlite3.wip"
LEGACY_CURATION_HISTORY_STATE_FILE = "legacy-curation-history-import.json"
LEGACY_CURATION_HISTORY_SCHEMA_VERSION = 1

PRIMARY_TABLES = (
    "curation_runs",
    "curation_run_semantic_results",
    "curation_episodes",
    "curation_episode_articles",
    "curation_seed_items",
    "curation_seed_candidates",
    "curation_seed_semantic_results",
    "curation_items",
    "curation_item_spans",
    "curation_relations",
    "curation_author_overrides",
    "curation_revisions",
)

# Parent tables precede children. curation_episodes is self-referential and is
# inserted under PRAGMA defer_foreign_keys within the workspace transaction.
TABLE_ORDER = (
    "projects",
    "raw_artifacts",
    "boards",
    "aggregate_articles",
    "fetch_records",
    "threads",
    "parse_records",
    "posts",
    "post_observations",
    "listed_posts",
    "author_identities",
    "match_runs",
    "match_candidates",
    "classification_runs",
    "post_classifications",
    "semantic_tasks",
    "semantic_results",
    "curation_runs",
    "curation_run_semantic_results",
    "curation_episodes",
    "curation_episode_articles",
    "curation_seed_items",
    "curation_seed_candidates",
    "curation_seed_semantic_results",
    "curation_items",
    "curation_item_spans",
    "curation_relations",
    "curation_author_overrides",
    "curation_revisions",
)

METADATA_TABLES = (
    "legacy_curation_history_imports",
    "legacy_curation_history_tables",
    "legacy_curation_history_row_hashes",
)
IMMUTABILITY_TRIGGER_PREFIX = "legacy_curation_history_immutable_"


def validate_fk_dependency_closure(source: sqlite3.Connection) -> None:
    """Require exactly the parent closure rooted at the 12 curation tables."""
    source_tables = {
        str(row[0])
        for row in source.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"
        )
    }
    closure: set[str] = set()
    pending = list(PRIMARY_TABLES)
    while pending:
        table = pending.pop()
        if table in closure:
            continue
        if table not in source_tables:
            raise ConversionError("legacy_curation_table_missing")
        closure.add(table)
        for row in source.execute(f'PRAGMA foreign_key_list("{table}")'):
            parent = str(row[2])
            if parent not in closure:
                pending.append(parent)
    if closure != set(TABLE_ORDER):
        raise ConversionError("legacy_curation_fk_closure_mismatch")

    positions = {table: index for index, table in enumerate(TABLE_ORDER)}
    for table in TABLE_ORDER:
        for row in source.execute(f'PRAGMA foreign_key_list("{table}")'):
            parent = str(row[2])
            if parent != table and positions[parent] >= positions[table]:
                raise ConversionError("legacy_curation_fk_order_invalid")


def create_history_metadata_schema(connection: sqlite3.Connection) -> None:
    connection.execute(
        """CREATE TABLE legacy_curation_history_imports (
               singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
               schema_version INTEGER NOT NULL CHECK (schema_version = 1),
               workspace_id TEXT NOT NULL,
               archive_project_uuid TEXT NOT NULL,
               backup_set_id TEXT NOT NULL,
               source_database_sha256 TEXT NOT NULL,
               operation_sha256 TEXT NOT NULL,
               b3_stage_operation_sha256 TEXT NOT NULL,
               b3_workspace_operation_sha256 TEXT NOT NULL,
               status TEXT NOT NULL CHECK (status IN ('in_progress', 'complete')),
               table_count INTEGER NOT NULL CHECK (table_count >= 0),
               row_count INTEGER NOT NULL CHECK (row_count >= 0),
               primary_table_count INTEGER NOT NULL CHECK (primary_table_count >= 0),
               primary_row_count INTEGER NOT NULL CHECK (primary_row_count >= 0),
               dependency_table_count INTEGER NOT NULL
                   CHECK (dependency_table_count >= 0),
               dependency_row_count INTEGER NOT NULL
                   CHECK (dependency_row_count >= 0),
               created_at TEXT NOT NULL,
               completed_at TEXT
           )"""
    )
    connection.execute(
        """CREATE TABLE legacy_curation_history_tables (
               source_table TEXT PRIMARY KEY,
               table_role TEXT NOT NULL CHECK (table_role IN ('primary', 'dependency')),
               target_store TEXT NOT NULL,
               source_sha256 TEXT NOT NULL,
               source_row_count INTEGER NOT NULL CHECK (source_row_count >= 0)
           )"""
    )
    connection.execute(
        """CREATE TABLE legacy_curation_history_row_hashes (
               workspace_id TEXT NOT NULL,
               archive_project_uuid TEXT NOT NULL,
               backup_set_id TEXT NOT NULL,
               source_table TEXT NOT NULL REFERENCES
                   legacy_curation_history_tables(source_table),
               legacy_pk_json TEXT NOT NULL,
               source_row_sha256 TEXT NOT NULL,
               PRIMARY KEY (
                   workspace_id, archive_project_uuid, backup_set_id,
                   source_table, legacy_pk_json
               )
           )"""
    )
    connection.execute(
        f"PRAGMA user_version = {LEGACY_CURATION_HISTORY_SCHEMA_VERSION}"
    )


def copy_history_table_schema(
    source: sqlite3.Connection, target: sqlite3.Connection
) -> None:
    validate_fk_dependency_closure(source)
    copy_legacy_table_schema(source, target, table_order=TABLE_ORDER)
    for table in TABLE_ORDER:
        triggers = source.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? "
            "ORDER BY name",
            (table,),
        ).fetchall()
        for row in triggers:
            if not isinstance(row[0], str):
                raise ConversionError("legacy_curation_trigger_definition_invalid")
            target.execute(str(row[0]))
    validate_history_table_definitions(source, target)


def validate_history_table_definitions(
    source: sqlite3.Connection, target: sqlite3.Connection
) -> None:
    validate_legacy_table_definitions(source, target, table_order=TABLE_ORDER)
    for table in TABLE_ORDER:
        source_triggers = tuple(
            (str(row[0]), str(row[1]))
            for row in source.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type='trigger' AND tbl_name=? ORDER BY name",
                (table,),
            )
        )
        target_triggers = tuple(
            (str(row[0]), str(row[1]))
            for row in target.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type='trigger' AND tbl_name=? ORDER BY name",
                (table,),
            )
            if not str(row[0]).startswith(IMMUTABILITY_TRIGGER_PREFIX)
        )
        if source_triggers != target_triggers:
            raise ConversionError("legacy_curation_trigger_definition_mismatch")


def install_history_immutability(connection: sqlite3.Connection) -> None:
    for table in (*TABLE_ORDER, *METADATA_TABLES):
        for action in ("UPDATE", "DELETE"):
            trigger = f"{IMMUTABILITY_TRIGGER_PREFIX}{table}_{action.lower()}"
            connection.execute(
                f"""CREATE TRIGGER {trigger}
                    BEFORE {action} ON "{table}"
                    BEGIN
                        SELECT RAISE(ABORT, 'legacy curation history is immutable');
                    END"""
            )


def validate_history_immutability(connection: sqlite3.Connection) -> None:
    expected = {
        f"{IMMUTABILITY_TRIGGER_PREFIX}{table}_{action.lower()}"
        for table in (*TABLE_ORDER, *METADATA_TABLES)
        for action in ("UPDATE", "DELETE")
    }
    actual = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger'"
        )
        if str(row[0]).startswith(IMMUTABILITY_TRIGGER_PREFIX)
    }
    if actual != expected:
        raise ConversionError("legacy_curation_immutability_invalid")


def validate_history_store_schema(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    expected = set(TABLE_ORDER) | set(METADATA_TABLES)
    actual = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"
        )
    }
    if (
        version is None
        or int(version[0]) != LEGACY_CURATION_HISTORY_SCHEMA_VERSION
        or actual != expected
    ):
        raise ConversionError("legacy_curation_schema_invalid")
    validate_history_immutability(connection)
