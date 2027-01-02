"""Bounded row copy and identity checks for Phase 7-B4 curation history."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from novel_core.phase6_conversion.legacy_curation_history_schema import (
    LEGACY_CURATION_HISTORY_SCHEMA_VERSION,
    METADATA_TABLES,
    PRIMARY_TABLES,
    create_history_metadata_schema,
)
from novel_core.phase6_conversion.legacy_parse_history_models import (
    LegacyParseHistoryProgress,
    LegacyParseHistoryTableOperation,
)
from novel_core.phase6_conversion.legacy_source_history import _verify_crosswalk
from novel_core.phase6_conversion.models import ArchiveSelection, ConversionError
from novel_core.phase6_conversion.source import (
    row_crosswalk_material,
    table_columns_and_primary_key,
    table_rows,
)

_INSERT_BATCH_SIZE = 512
ProgressCallback = Callable[[LegacyParseHistoryProgress], None]


def open_store(path: Path, *, readonly: bool) -> sqlite3.Connection:
    mode = "ro" if readonly else "rw"
    connection = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=10.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 10000")
    if readonly:
        connection.execute("PRAGMA query_only = ON")
    return connection


def initialize_store(
    connection: sqlite3.Connection,
    *,
    selection: ArchiveSelection,
    backup_set_id: str,
    operation_sha256: str,
    b3_stage_operation_sha256: str,
    b3_workspace_operation_sha256: str,
    operations: tuple[LegacyParseHistoryTableOperation, ...],
) -> None:
    existing_tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"
        )
    }
    if existing_tables:
        if not set(METADATA_TABLES).issubset(existing_tables):
            raise ConversionError("legacy_curation_store_unrecognized")
        state = read_store_state(connection)
        validate_store_identity(
            connection,
            state,
            selection=selection,
            backup_set_id=backup_set_id,
            operation_sha256=operation_sha256,
            b3_stage_operation_sha256=b3_stage_operation_sha256,
            b3_workspace_operation_sha256=b3_workspace_operation_sha256,
            operations=operations,
        )
        return

    connection.execute("BEGIN EXCLUSIVE")
    try:
        create_history_metadata_schema(connection)
        primary_operations = tuple(
            item for item in operations if item.source_table in PRIMARY_TABLES
        )
        dependency_operations = tuple(
            item for item in operations if item.source_table not in PRIMARY_TABLES
        )
        connection.execute(
            """INSERT INTO legacy_curation_history_imports (
                   singleton, schema_version, workspace_id, archive_project_uuid,
                   backup_set_id, source_database_sha256, operation_sha256,
                   b3_stage_operation_sha256, b3_workspace_operation_sha256,
                   status, table_count, row_count, primary_table_count,
                   primary_row_count, dependency_table_count, dependency_row_count,
                   created_at, completed_at
               ) VALUES (
                   1, ?, ?, ?, ?, ?, ?, ?, ?, 'in_progress',
                   ?, ?, ?, ?, ?, ?, ?, NULL
               )
               """,
            (
                LEGACY_CURATION_HISTORY_SCHEMA_VERSION,
                selection.workspace_id,
                selection.project_uuid,
                backup_set_id,
                selection.database_sha256,
                operation_sha256,
                b3_stage_operation_sha256,
                b3_workspace_operation_sha256,
                len(operations),
                sum(item.source_row_count for item in operations),
                len(primary_operations),
                sum(item.source_row_count for item in primary_operations),
                len(dependency_operations),
                sum(item.source_row_count for item in dependency_operations),
                datetime.now(UTC).isoformat(timespec="seconds"),
            ),
        )
        connection.executemany(
            """INSERT INTO legacy_curation_history_tables VALUES (?, ?, ?, ?, ?)""",
            (
                (
                    item.source_table,
                    "primary" if item.source_table in PRIMARY_TABLES else "dependency",
                    item.target_store,
                    item.source_sha256,
                    item.source_row_count,
                )
                for item in operations
            ),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def read_store_state(connection: sqlite3.Connection) -> sqlite3.Row:
    version = connection.execute("PRAGMA user_version").fetchone()
    row = connection.execute(
        "SELECT * FROM legacy_curation_history_imports WHERE singleton=1"
    ).fetchone()
    if (
        version is None
        or int(version[0]) != LEGACY_CURATION_HISTORY_SCHEMA_VERSION
        or not isinstance(row, sqlite3.Row)
        or int(row["schema_version"]) != LEGACY_CURATION_HISTORY_SCHEMA_VERSION
    ):
        raise ConversionError("legacy_curation_store_state_invalid")
    return row


def validate_store_identity(
    connection: sqlite3.Connection,
    state: sqlite3.Row,
    *,
    selection: ArchiveSelection,
    backup_set_id: str,
    operation_sha256: str,
    b3_stage_operation_sha256: str,
    b3_workspace_operation_sha256: str,
    operations: tuple[LegacyParseHistoryTableOperation, ...],
) -> None:
    primary_operations = tuple(
        item for item in operations if item.source_table in PRIMARY_TABLES
    )
    dependency_operations = tuple(
        item for item in operations if item.source_table not in PRIMARY_TABLES
    )
    expected = (
        "in_progress",
        selection.workspace_id,
        selection.project_uuid,
        backup_set_id,
        selection.database_sha256,
        operation_sha256,
        b3_stage_operation_sha256,
        b3_workspace_operation_sha256,
        len(operations),
        sum(item.source_row_count for item in operations),
        len(primary_operations),
        sum(item.source_row_count for item in primary_operations),
        len(dependency_operations),
        sum(item.source_row_count for item in dependency_operations),
    )
    actual = (
        str(state["status"]),
        str(state["workspace_id"]),
        str(state["archive_project_uuid"]),
        str(state["backup_set_id"]),
        str(state["source_database_sha256"]),
        str(state["operation_sha256"]),
        str(state["b3_stage_operation_sha256"]),
        str(state["b3_workspace_operation_sha256"]),
        int(state["table_count"]),
        int(state["row_count"]),
        int(state["primary_table_count"]),
        int(state["primary_row_count"]),
        int(state["dependency_table_count"]),
        int(state["dependency_row_count"]),
    )
    if actual not in {expected, ("complete", *expected[1:])}:
        raise ConversionError("legacy_curation_identity_conflict")

    stored_count = connection.execute(
        "SELECT COUNT(*) FROM legacy_curation_history_tables"
    ).fetchone()
    if stored_count is None or int(stored_count[0]) != len(operations):
        raise ConversionError("legacy_curation_identity_conflict")
    for operation in operations:
        row = connection.execute(
            """SELECT table_role, target_store, source_sha256, source_row_count
               FROM legacy_curation_history_tables WHERE source_table=?""",
            (operation.source_table,),
        ).fetchone()
        expected_role = (
            "primary" if operation.source_table in PRIMARY_TABLES else "dependency"
        )
        if row is None or tuple(row) != (
            expected_role,
            operation.target_store,
            operation.source_sha256,
            operation.source_row_count,
        ):
            raise ConversionError("legacy_curation_identity_conflict")


def validate_complete_store(
    connection: sqlite3.Connection,
    state: sqlite3.Row,
    operations: tuple[LegacyParseHistoryTableOperation, ...],
) -> None:
    if state["status"] != "complete" or state["completed_at"] is None:
        raise ConversionError("legacy_curation_store_incomplete")
    for operation in operations:
        row = connection.execute(
            """SELECT table_role, target_store, source_sha256, source_row_count
               FROM legacy_curation_history_tables WHERE source_table=?""",
            (operation.source_table,),
        ).fetchone()
        expected_role = (
            "primary" if operation.source_table in PRIMARY_TABLES else "dependency"
        )
        if row is None or tuple(row) != (
            expected_role,
            operation.target_store,
            operation.source_sha256,
            operation.source_row_count,
        ):
            raise ConversionError("legacy_curation_store_incomplete")


def copy_table_rows(
    *,
    source: sqlite3.Connection,
    target: sqlite3.Connection,
    ledger: sqlite3.Connection,
    selection: ArchiveSelection,
    backup_set_id: str,
    operation: LegacyParseHistoryTableOperation,
    callback: ProgressCallback | None,
    workspaces_completed: int,
    workspaces_total: int,
) -> int:
    table = operation.source_table
    columns, primary_key = table_columns_and_primary_key(source, table)
    digest = hashlib.sha256()
    row_count = 0
    values: list[tuple[object, ...]] = []
    hashes: list[tuple[str, str, str, str, str, str]] = []
    quoted_columns = ", ".join(f'"{column}"' for column in columns)
    placeholders = ", ".join("?" for _ in columns)
    insert_sql = f'INSERT INTO "{table}" ({quoted_columns}) VALUES ({placeholders})'
    hash_sql = (
        "INSERT INTO legacy_curation_history_row_hashes "
        "(workspace_id, archive_project_uuid, backup_set_id, source_table, "
        "legacy_pk_json, source_row_sha256) VALUES (?, ?, ?, ?, ?, ?)"
    )

    for row in table_rows(source, table):
        legacy_pk_json, source_row_sha256 = row_crosswalk_material(row, primary_key)
        digest.update(legacy_pk_json.encode("utf-8"))
        digest.update(b"\0")
        digest.update(source_row_sha256.encode("ascii"))
        digest.update(b"\n")
        if table == "raw_artifacts":
            _verify_raw_artifact_crosswalk(
                ledger,
                workspace_id=selection.workspace_id,
                project_uuid=selection.project_uuid,
                legacy_pk=legacy_pk_json,
                expected_hash=source_row_sha256,
                target_store=operation.target_store,
                artifact_sha256=str(row["sha256"]),
            )
        else:
            try:
                _verify_crosswalk(
                    ledger,
                    workspace_id=selection.workspace_id,
                    project_uuid=selection.project_uuid,
                    table=table,
                    legacy_pk=legacy_pk_json,
                    expected_hash=source_row_sha256,
                    target_store=operation.target_store,
                    expected_status="unprojected_legacy_preserved",
                    expected_target=None,
                )
            except ConversionError as error:
                raise ConversionError("legacy_curation_ledger_row_mismatch") from error
        values.append(tuple(row[column] for column in columns))
        hashes.append(
            (
                selection.workspace_id,
                selection.project_uuid,
                backup_set_id,
                table,
                legacy_pk_json,
                source_row_sha256,
            )
        )
        row_count += 1
        if len(values) >= _INSERT_BATCH_SIZE:
            target.executemany(insert_sql, values)
            target.executemany(hash_sql, hashes)
            values.clear()
            hashes.clear()
            _emit_progress(
                callback,
                selection=selection,
                operation=operation,
                rows_completed=row_count,
                workspaces_completed=workspaces_completed,
                workspaces_total=workspaces_total,
            )

    if values:
        target.executemany(insert_sql, values)
        target.executemany(hash_sql, hashes)
    if (
        row_count != operation.source_row_count
        or digest.hexdigest() != operation.source_sha256
    ):
        raise ConversionError("legacy_curation_b2_table_hash_mismatch")
    return row_count


def _verify_raw_artifact_crosswalk(
    ledger: sqlite3.Connection,
    *,
    workspace_id: str,
    project_uuid: str,
    legacy_pk: str,
    expected_hash: str,
    target_store: str,
    artifact_sha256: str,
) -> None:
    row = ledger.execute(
        """SELECT target_store, target_key_json, transform_status, source_hash,
                  row_count
           FROM row_crosswalk
           WHERE workspace_id=? AND archive_uuid=? AND source_table='raw_artifacts'
             AND legacy_pk_json=?""",
        (workspace_id, project_uuid, legacy_pk),
    ).fetchone()
    if row is None:
        raise ConversionError("legacy_curation_ledger_row_mismatch")
    status = str(row[2])
    if status == "projected":
        expected_target = artifact_sha256
    elif status == "unprojected_legacy_preserved":
        expected_target = None
    else:
        raise ConversionError("legacy_curation_ledger_row_mismatch")
    expected_target_key = (
        None
        if expected_target is None
        else json.dumps(expected_target, ensure_ascii=False)
    )
    if tuple(row) != (
        target_store,
        expected_target_key,
        status,
        expected_hash,
        1,
    ):
        raise ConversionError("legacy_curation_ledger_row_mismatch")


def _emit_progress(
    callback: ProgressCallback | None,
    *,
    selection: ArchiveSelection,
    operation: LegacyParseHistoryTableOperation,
    rows_completed: int,
    workspaces_completed: int,
    workspaces_total: int,
) -> None:
    if callback is None:
        return
    callback(
        LegacyParseHistoryProgress(
            "table_rows",
            selection.workspace_id,
            operation.source_table,
            rows_completed,
            operation.source_row_count,
            workspaces_completed,
            workspaces_total,
        )
    )
