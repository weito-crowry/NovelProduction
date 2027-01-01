"""Batch row copy and per-workspace store helpers."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from novel_core.phase6_backup.models import (
    ensure_safe_child,
    is_regular_file,
    sha256_file,
)
from novel_core.phase6_conversion.legacy_parse_history_models import (
    LegacyParseHistoryProgress,
    LegacyParseHistoryProgressCallback,
    LegacyParseHistoryTableOperation,
)
from novel_core.phase6_conversion.legacy_parse_history_schema import (
    LEGACY_PARSE_COLUMNS,
    LEGACY_PARSE_HISTORY_SCHEMA_VERSION,
    create_history_metadata_schema,
)
from novel_core.phase6_conversion.legacy_source_history import _verify_crosswalk
from novel_core.phase6_conversion.models import ArchiveSelection, ConversionError
from novel_core.phase6_conversion.source import (
    row_crosswalk_material,
    table_columns_and_primary_key,
    table_rows,
)

_INSERT_BATCH_SIZE = 500


def copy_or_verify_table(
    *,
    archive_connection: sqlite3.Connection,
    b1_connection: sqlite3.Connection,
    raw_root: Path,
    target: sqlite3.Connection,
    ledger: sqlite3.Connection,
    selection: ArchiveSelection,
    backup_set_id: str,
    operation: LegacyParseHistoryTableOperation,
    insert_rows: bool,
    progress_callback: LegacyParseHistoryProgressCallback | None,
    workspaces_completed: int,
    workspaces_total: int,
) -> int:
    table = operation.source_table
    columns, primary_key = table_columns_and_primary_key(archive_connection, table)
    if tuple(columns) != LEGACY_PARSE_COLUMNS[table]:
        raise ConversionError("legacy_parse_columns_invalid")
    digest = hashlib.sha256()
    row_count = 0
    value_batch: list[tuple[object, ...]] = []
    hash_batch: list[tuple[str, str, str, str, str, str]] = []
    quoted_columns = ", ".join(f'"{column}"' for column in columns)
    placeholders = ", ".join("?" for _ in columns)
    insert_sql = f'INSERT INTO "{table}" ({quoted_columns}) VALUES ({placeholders})'
    where_clause = " AND ".join(f'"{column}"=?' for column in primary_key)
    hash_sql = (
        "INSERT INTO legacy_parse_history_row_hashes "
        "(workspace_id, archive_project_uuid, backup_set_id, source_table, "
        "legacy_pk_json, source_row_sha256) VALUES (?, ?, ?, ?, ?, ?)"
    )

    for row in table_rows(archive_connection, table):
        legacy_pk_json, source_row_sha256 = row_crosswalk_material(row, primary_key)
        digest.update(legacy_pk_json.encode("utf-8"))
        digest.update(b"\0")
        digest.update(source_row_sha256.encode("ascii"))
        digest.update(b"\n")
        expected_target = str(row["sha256"]) if table == "raw_artifacts" else None
        _verify_crosswalk(
            ledger,
            workspace_id=selection.workspace_id,
            project_uuid=selection.project_uuid,
            table=table,
            legacy_pk=legacy_pk_json,
            expected_hash=source_row_sha256,
            target_store=operation.target_store,
            expected_status=(
                "projected"
                if table == "raw_artifacts"
                else "unprojected_legacy_preserved"
            ),
            expected_target=expected_target,
        )
        if table == "fetch_records":
            verify_b1_fetch_row(
                b1_connection,
                selection=selection,
                backup_set_id=backup_set_id,
                row=row,
                source_row_sha256=source_row_sha256,
            )
        elif table == "raw_artifacts":
            verify_b1_raw_row(b1_connection, raw_root, row)
        elif table == "parse_records":
            verify_parse_fetch_raw(archive_connection, row)

        if insert_rows:
            value_batch.append(tuple(row[column] for column in columns))
            hash_batch.append(
                (
                    selection.workspace_id,
                    selection.project_uuid,
                    backup_set_id,
                    table,
                    legacy_pk_json,
                    source_row_sha256,
                )
            )
            if len(value_batch) >= _INSERT_BATCH_SIZE:
                target.executemany(insert_sql, value_batch)
                target.executemany(hash_sql, hash_batch)
                value_batch.clear()
                hash_batch.clear()
        else:
            saved = target.execute(
                """SELECT source_row_sha256 FROM legacy_parse_history_row_hashes
                   WHERE workspace_id=? AND archive_project_uuid=?
                     AND source_table=? AND legacy_pk_json=?""",
                (selection.workspace_id, selection.project_uuid, table, legacy_pk_json),
            ).fetchone()
            if saved is None or str(saved[0]) != source_row_sha256:
                raise ConversionError("legacy_parse_completed_row_hash_mismatch")
            target_row = target.execute(
                f'SELECT {quoted_columns} FROM "{table}" WHERE {where_clause}',
                tuple(row[column] for column in primary_key),
            ).fetchone()
            expected_values = tuple(row[column] for column in columns)
            if target_row is None or tuple(target_row) != expected_values:
                raise ConversionError("legacy_parse_completed_row_mismatch")
        row_count += 1
        if row_count % _INSERT_BATCH_SIZE == 0 and progress_callback is not None:
            progress_callback(
                LegacyParseHistoryProgress(
                    "table_rows",
                    selection.workspace_id,
                    table,
                    row_count,
                    operation.source_row_count,
                    workspaces_completed,
                    workspaces_total,
                )
            )

    if value_batch:
        target.executemany(insert_sql, value_batch)
        target.executemany(hash_sql, hash_batch)
    if (
        row_count != operation.source_row_count
        or digest.hexdigest() != operation.source_sha256
    ):
        raise ConversionError("legacy_parse_table_fingerprint_mismatch")
    if (
        row_count > 0
        and row_count % _INSERT_BATCH_SIZE != 0
        and progress_callback is not None
    ):
        progress_callback(
            LegacyParseHistoryProgress(
                "table_rows",
                selection.workspace_id,
                table,
                row_count,
                operation.source_row_count,
                workspaces_completed,
                workspaces_total,
            )
        )
    if insert_rows:
        stored_count = target.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()
        if stored_count is None or int(stored_count[0]) != row_count:
            raise ConversionError("legacy_parse_stored_table_count_mismatch")
    else:
        stored_count = target.execute(
            "SELECT COUNT(*) FROM legacy_parse_history_row_hashes "
            "WHERE workspace_id=? AND archive_project_uuid=? AND source_table=?",
            (selection.workspace_id, selection.project_uuid, table),
        ).fetchone()
        if stored_count is None or int(stored_count[0]) != row_count:
            raise ConversionError("legacy_parse_stored_hash_count_mismatch")
    return row_count


def verify_b1_fetch_row(
    connection: sqlite3.Connection,
    *,
    selection: ArchiveSelection,
    backup_set_id: str,
    row: sqlite3.Row,
    source_row_sha256: str,
) -> None:
    stored = connection.execute(
        """SELECT * FROM legacy_fetch_records
           WHERE archive_workspace_id=? AND project_id=? AND id=?""",
        (selection.workspace_id, selection.project_uuid, int(row["id"])),
    ).fetchone()
    if stored is None:
        raise ConversionError("legacy_parse_b1_fetch_missing")
    source_columns = LEGACY_PARSE_COLUMNS["fetch_records"]
    source_values = tuple(row[column] for column in source_columns if column != "id")
    stored_columns = (
        "project_id",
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
    )
    stored_values = tuple(stored[column] for column in stored_columns)
    if (
        int(stored["id"]) != int(row["id"])
        or str(stored["backup_set_id"]) != backup_set_id
        or str(stored["source_row_sha256"]) != source_row_sha256
        or str(stored["archive_workspace_id"]) != selection.workspace_id
        or source_values != stored_values
    ):
        raise ConversionError("legacy_parse_b1_fetch_mismatch")


def verify_b1_raw_row(
    connection: sqlite3.Connection, raw_root: Path, row: sqlite3.Row
) -> None:
    digest = str(row["sha256"])
    stored = connection.execute(
        "SELECT sha256, size_bytes, relative_path, created_at "
        "FROM raw_artifacts WHERE sha256=?",
        (digest,),
    ).fetchone()
    expected = (
        digest,
        int(row["size_bytes"]),
        str(row["relative_path"]),
        str(row["created_at"]),
    )
    if stored is None or tuple(stored) != expected:
        raise ConversionError("legacy_parse_b1_raw_metadata_mismatch")
    raw_path = ensure_safe_child(raw_root, f"{digest}.bin")
    if not is_regular_file(raw_path):
        raise ConversionError("legacy_parse_b1_raw_file_mismatch")
    try:
        size, actual_digest = sha256_file(raw_path)
    except (OSError, RuntimeError, ValueError, TypeError) as error:
        raise ConversionError("legacy_parse_b1_raw_file_mismatch") from error
    if size != int(row["size_bytes"]) or actual_digest != digest:
        raise ConversionError("legacy_parse_b1_raw_file_mismatch")


def verify_parse_fetch_raw(source: sqlite3.Connection, row: sqlite3.Row) -> None:
    fetch = source.execute(
        "SELECT status, artifact_sha256 FROM fetch_records WHERE id=?",
        (int(row["fetch_id"]),),
    ).fetchone()
    if fetch is None:
        raise ConversionError("legacy_parse_fetch_missing")
    if (
        fetch["status"] != "succeeded"
        or fetch["artifact_sha256"] != row["artifact_sha256"]
    ):
        raise ConversionError("legacy_parse_fetch_raw_mismatch")
    raw = source.execute(
        "SELECT 1 FROM raw_artifacts WHERE sha256=?", (str(row["artifact_sha256"]),)
    ).fetchone()
    if raw is None:
        raise ConversionError("legacy_parse_raw_reference_missing")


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
        if "legacy_parse_history_imports" not in existing_tables:
            raise ConversionError("legacy_parse_store_unrecognized")
        state = read_store_state(connection)
        validate_store_identity(
            connection,
            state,
            selection=selection,
            backup_set_id=backup_set_id,
            operation_sha256=operation_sha256,
            operations=operations,
        )
        return

    connection.execute("BEGIN EXCLUSIVE")
    try:
        create_history_metadata_schema(connection)
        total_rows = sum(item.source_row_count for item in operations)
        connection.execute(
            """INSERT INTO legacy_parse_history_imports VALUES (
                   1, ?, ?, ?, ?, ?, ?, 'in_progress', ?, ?, ?, NULL
               )""",
            (
                LEGACY_PARSE_HISTORY_SCHEMA_VERSION,
                selection.workspace_id,
                selection.project_uuid,
                backup_set_id,
                selection.database_sha256,
                operation_sha256,
                len(operations),
                total_rows,
                datetime.now(UTC).isoformat(timespec="seconds"),
            ),
        )
        connection.executemany(
            "INSERT INTO legacy_parse_history_tables VALUES (?, ?, ?, ?)",
            (
                (
                    item.source_table,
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
        "SELECT * FROM legacy_parse_history_imports WHERE singleton=1"
    ).fetchone()
    if (
        version is None
        or int(version[0]) != LEGACY_PARSE_HISTORY_SCHEMA_VERSION
        or not isinstance(row, sqlite3.Row)
        or int(row["schema_version"]) != LEGACY_PARSE_HISTORY_SCHEMA_VERSION
    ):
        raise ConversionError("legacy_parse_store_state_invalid")
    return row


def validate_store_identity(
    connection: sqlite3.Connection,
    state: sqlite3.Row,
    *,
    selection: ArchiveSelection,
    backup_set_id: str,
    operation_sha256: str,
    operations: tuple[LegacyParseHistoryTableOperation, ...],
) -> None:
    if (
        state["status"] not in {"in_progress", "complete"}
        or str(state["workspace_id"]) != selection.workspace_id
        or str(state["archive_project_uuid"]) != selection.project_uuid
        or str(state["backup_set_id"]) != backup_set_id
        or str(state["source_database_sha256"]) != selection.database_sha256
        or str(state["operation_sha256"]) != operation_sha256
        or int(state["table_count"]) != len(operations)
        or int(state["row_count"]) != sum(item.source_row_count for item in operations)
    ):
        raise ConversionError("legacy_parse_identity_conflict")
    table_count = connection.execute(
        "SELECT COUNT(*) FROM legacy_parse_history_tables"
    ).fetchone()
    if table_count is None or int(table_count[0]) != len(operations):
        raise ConversionError("legacy_parse_identity_conflict")
    for operation in operations:
        row = connection.execute(
            """SELECT target_store, source_sha256, source_row_count
               FROM legacy_parse_history_tables WHERE source_table=?""",
            (operation.source_table,),
        ).fetchone()
        if row is None or tuple(row) != (
            operation.target_store,
            operation.source_sha256,
            operation.source_row_count,
        ):
            raise ConversionError("legacy_parse_identity_conflict")


def validate_store_counts(
    connection: sqlite3.Connection,
    state: sqlite3.Row,
    operations: tuple[LegacyParseHistoryTableOperation, ...],
) -> None:
    if state["status"] != "complete" or state["completed_at"] is None:
        raise ConversionError("legacy_parse_store_incomplete")
    row_hash_count = connection.execute(
        "SELECT COUNT(*) FROM legacy_parse_history_row_hashes"
    ).fetchone()
    expected = sum(item.source_row_count for item in operations)
    if row_hash_count is None or int(row_hash_count[0]) != expected:
        raise ConversionError("legacy_parse_store_incomplete")
    for operation in operations:
        stored = connection.execute(
            f'SELECT COUNT(*) FROM "{operation.source_table}"'
        ).fetchone()
        if stored is None or int(stored[0]) != operation.source_row_count:
            raise ConversionError("legacy_parse_store_incomplete")


def emit_progress(
    callback: LegacyParseHistoryProgressCallback | None,
    *,
    phase: Literal[
        "workspace_started",
        "table_started",
        "table_rows",
        "table_complete",
        "workspace_complete",
    ],
    selection: ArchiveSelection,
    source_table: str | None,
    rows_completed: int,
    rows_total: int,
    workspaces_completed: int,
    workspaces_total: int,
) -> None:
    if callback is None:
        return
    from novel_core.phase6_conversion.legacy_parse_history_models import (
        LegacyParseHistoryProgress,
    )

    callback(
        LegacyParseHistoryProgress(
            phase,
            selection.workspace_id,
            source_table,
            rows_completed,
            rows_total,
            workspaces_completed,
            workspaces_total,
        )
    )
