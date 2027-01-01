"""Stage identity and B2 ledger helpers for legacy parse history import."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path
from typing import Any, Literal

from novel_core.phase6_backup.models import (
    BackupError,
    atomic_write_json,
    canonical_json_bytes,
    ensure_safe_child,
    is_regular_file,
    load_json,
)
from novel_core.phase6_conversion.legacy_parse_history_models import (
    LegacyParseHistoryTableOperation,
)
from novel_core.phase6_conversion.legacy_parse_history_schema import (
    LEGACY_PARSE_HISTORY_SCHEMA_VERSION,
    LEGACY_PARSE_HISTORY_STATE_FILE,
    LEGACY_PARSE_TABLE_ORDER,
)
from novel_core.phase6_conversion.models import (
    LEGACY_ONLY_STORE,
    LEGACY_SOURCE_HISTORY_IMPORT_STATE_VERSION,
    PROJECTED_STORE,
    TRANSFORM_VERSION,
    ArchiveSelection,
    ConversionError,
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def validate_b1_history_marker(
    output_stage: Path, backup_set_id: str, archive_count: int
) -> dict[str, Any]:
    path = ensure_safe_child(output_stage, "legacy-source-history-import.json")
    if not is_regular_file(path):
        raise ConversionError("legacy_parse_b1_history_marker_missing")
    state = load_json(path)
    if not isinstance(state, dict):
        raise ConversionError("legacy_parse_b1_history_marker_invalid")
    operation_sha256 = state.get("operation_sha256")
    if (
        state.get("schema_version") != LEGACY_SOURCE_HISTORY_IMPORT_STATE_VERSION
        or state.get("status") != "complete"
        or state.get("backup_set_id") != backup_set_id
        or state.get("archive_count") != archive_count
        or not isinstance(operation_sha256, str)
        or _SHA256.fullmatch(operation_sha256) is None
    ):
        raise ConversionError("legacy_parse_b1_history_marker_invalid")
    return state


def validate_ledger_header(ledger: sqlite3.Connection, request: dict[str, Any]) -> None:
    version = ledger.execute("PRAGMA user_version").fetchone()
    row = ledger.execute(
        "SELECT schema_version, backup_set_id, source_manifest_sha256, "
        "transform_version FROM ledger_metadata WHERE singleton=1"
    ).fetchone()
    expected = (
        1,
        request["backup_set_id"],
        request["source_manifest_sha256"],
        TRANSFORM_VERSION,
    )
    if version is None or int(version[0]) != 1 or row is None or tuple(row) != expected:
        raise ConversionError("legacy_parse_ledger_identity_mismatch")


def load_table_operations(
    ledger: sqlite3.Connection,
    selection: ArchiveSelection,
    backup_set_id: str,
    *,
    table_order: tuple[str, ...] = LEGACY_PARSE_TABLE_ORDER,
) -> tuple[LegacyParseHistoryTableOperation, ...]:
    operations: list[LegacyParseHistoryTableOperation] = []
    for table in table_order:
        expected_store = (
            PROJECTED_STORE if table == "raw_artifacts" else LEGACY_ONLY_STORE
        )
        rows = ledger.execute(
            """SELECT target_store, transform_version, source_sha256,
                      source_row_count, status
               FROM operations
               WHERE backup_set_id=? AND workspace_id=? AND archive_project_uuid=?
                 AND source_table=?""",
            (backup_set_id, selection.workspace_id, selection.project_uuid, table),
        ).fetchall()
        if len(rows) != 1:
            raise ConversionError("legacy_parse_ledger_operation_missing")
        row = rows[0]
        count = int(selection.expected_table_counts.get(table, -1))
        if (
            str(row[0]) != expected_store
            or str(row[1]) != TRANSFORM_VERSION
            or not isinstance(row[2], str)
            or _SHA256.fullmatch(str(row[2])) is None
            or int(row[3]) != count
            or str(row[4]) != "complete"
        ):
            raise ConversionError("legacy_parse_ledger_operation_mismatch")
        crosswalk_count = ledger.execute(
            """SELECT COUNT(*) FROM row_crosswalk
               WHERE workspace_id=? AND archive_uuid=? AND source_table=?""",
            (selection.workspace_id, selection.project_uuid, table),
        ).fetchone()
        if crosswalk_count is None or int(crosswalk_count[0]) != count:
            raise ConversionError("legacy_parse_ledger_crosswalk_count_mismatch")
        operations.append(
            LegacyParseHistoryTableOperation(table, expected_store, str(row[2]), count)
        )
    return tuple(operations)


def stage_operation_hash(
    *,
    backup_set_id: str,
    source_manifest_sha256: str,
    request: dict[str, Any],
    b1_history_operation_sha256: str,
    selected: tuple[ArchiveSelection, ...],
    plans_by_asset: dict[str, tuple[LegacyParseHistoryTableOperation, ...]],
) -> str:
    payload = {
        "backup_set_id": backup_set_id,
        "source_manifest_sha256": source_manifest_sha256,
        "request": request,
        "b1_history_operation_sha256": b1_history_operation_sha256,
        "workspaces": [
            {
                "asset_id": item.asset_id,
                "workspace_id": item.workspace_id,
                "project_uuid": item.project_uuid,
                "source_database_sha256": item.database_sha256,
                "tables": [
                    [
                        operation.source_table,
                        operation.target_store,
                        operation.source_sha256,
                        operation.source_row_count,
                    ]
                    for operation in plans_by_asset[item.asset_id]
                ],
            }
            for item in selected
        ],
    }
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def workspace_operation_hash(
    backup_set_id: str,
    selection: ArchiveSelection,
    operations: tuple[LegacyParseHistoryTableOperation, ...],
) -> str:
    payload = [
        backup_set_id,
        selection.workspace_id,
        selection.project_uuid,
        selection.database_sha256,
        [
            [
                operation.source_table,
                operation.target_store,
                operation.source_sha256,
                operation.source_row_count,
            ]
            for operation in operations
        ],
    ]
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def write_stage_state(
    output_stage: Path,
    *,
    operation_sha256: str,
    backup_set_id: str,
    status: Literal["in_progress", "complete"],
    archive_count: int | None = None,
    table_count: int | None = None,
    row_count: int | None = None,
    state_file: str = LEGACY_PARSE_HISTORY_STATE_FILE,
    extra_counts: dict[str, int] | None = None,
) -> None:
    path = ensure_safe_child(output_stage, state_file)
    counts = {
        "archive_count": archive_count,
        "table_count": table_count,
        "row_count": row_count,
        **(extra_counts or {}),
    }
    if path.exists() or path.is_symlink():
        if not is_regular_file(path):
            raise ConversionError("legacy_parse_state_invalid")
        try:
            value = load_json(path)
        except (BackupError, OSError, RuntimeError, ValueError, TypeError) as error:
            raise ConversionError("legacy_parse_state_invalid") from error
        if (
            not isinstance(value, dict)
            or value.get("schema_version") != LEGACY_PARSE_HISTORY_SCHEMA_VERSION
            or value.get("status") not in {"in_progress", "complete"}
            or value.get("backup_set_id") != backup_set_id
            or value.get("operation_sha256") != operation_sha256
        ):
            raise ConversionError("legacy_parse_identity_conflict")
        if value.get("status") == "complete" and status == "in_progress":
            return
        if value.get("status") == "complete" and status == "complete":
            if any(value.get(key) != count for key, count in counts.items()):
                raise ConversionError("legacy_parse_completion_counts_mismatch")
    document: dict[str, Any] = {
        "schema_version": LEGACY_PARSE_HISTORY_SCHEMA_VERSION,
        "status": status,
        "backup_set_id": backup_set_id,
        "operation_sha256": operation_sha256,
    }
    if status == "complete":
        if archive_count is None or table_count is None or row_count is None:
            raise ConversionError("legacy_parse_completion_counts_missing")
        for key, count in counts.items():
            if count is None:
                raise ConversionError("legacy_parse_completion_counts_missing")
            document[key] = int(count)
    try:
        atomic_write_json(path, document)
    except (BackupError, OSError, RuntimeError, ValueError, TypeError) as error:
        raise ConversionError("legacy_parse_state_write_failed") from error
