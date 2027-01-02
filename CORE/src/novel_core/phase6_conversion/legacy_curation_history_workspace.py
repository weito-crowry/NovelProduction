"""Workspace transaction copy and atomic publish for B4 curation history."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from novel_core.internal_archive_source_store import InternalArchiveSourceStore
from novel_core.phase6_backup.models import ensure_safe_child, is_regular_file
from novel_core.phase6_conversion.legacy_curation_history_rows import (
    ProgressCallback,
    copy_table_rows,
    initialize_store,
    open_store,
    read_store_state,
    validate_complete_store,
    validate_store_identity,
)
from novel_core.phase6_conversion.legacy_curation_history_schema import (
    LEGACY_CURATION_HISTORY_DATABASE,
    LEGACY_CURATION_HISTORY_WIP_DATABASE,
    PRIMARY_TABLES,
    copy_history_table_schema,
    install_history_immutability,
    validate_history_store_schema,
    validate_history_table_definitions,
)
from novel_core.phase6_conversion.legacy_parse_history_models import (
    LegacyParseHistoryProgress,
    LegacyParseHistoryTableOperation,
)
from novel_core.phase6_conversion.legacy_parse_history_workspace import (
    _validate_b1_batch,
)
from novel_core.phase6_conversion.models import ArchiveSelection, ConversionError
from novel_core.phase6_conversion.source import open_readonly


def import_workspace(
    *,
    output_stage: Path,
    ledger: sqlite3.Connection,
    selection: ArchiveSelection,
    operations: tuple[LegacyParseHistoryTableOperation, ...],
    backup_set_id: str,
    operation_sha256: str,
    b3_stage_operation_sha256: str,
    b3_workspace_operation_sha256: str,
    callback: ProgressCallback | None,
    workspaces_completed: int,
    workspaces_total: int,
) -> dict[str, Any]:
    workspace_root = ensure_safe_child(
        output_stage, f"internal/workspaces/{selection.workspace_id}"
    )
    b1_store = InternalArchiveSourceStore.open_readonly(workspace_root)
    if b1_store.workspace_id != selection.workspace_id:
        raise ConversionError("legacy_curation_b1_workspace_mismatch")
    with closing(open_readonly(b1_store.database_path)) as b1_connection:
        _validate_b1_batch(
            b1_connection,
            selection=selection,
            backup_set_id=backup_set_id,
        )
        archive_connection = open_readonly(selection.database_path)
        try:
            return _import_workspace_rows(
                archive_connection=archive_connection,
                workspace_root=workspace_root,
                ledger=ledger,
                selection=selection,
                operations=operations,
                backup_set_id=backup_set_id,
                operation_sha256=operation_sha256,
                b3_stage_operation_sha256=b3_stage_operation_sha256,
                b3_workspace_operation_sha256=b3_workspace_operation_sha256,
                callback=callback,
                workspaces_completed=workspaces_completed,
                workspaces_total=workspaces_total,
            )
        finally:
            archive_connection.close()


def _import_workspace_rows(
    *,
    archive_connection: sqlite3.Connection,
    workspace_root: Path,
    ledger: sqlite3.Connection,
    selection: ArchiveSelection,
    operations: tuple[LegacyParseHistoryTableOperation, ...],
    backup_set_id: str,
    operation_sha256: str,
    b3_stage_operation_sha256: str,
    b3_workspace_operation_sha256: str,
    callback: ProgressCallback | None,
    workspaces_completed: int,
    workspaces_total: int,
) -> dict[str, Any]:
    final_path = ensure_safe_child(workspace_root, LEGACY_CURATION_HISTORY_DATABASE)
    wip_path = ensure_safe_child(workspace_root, LEGACY_CURATION_HISTORY_WIP_DATABASE)
    if final_path.is_symlink() or wip_path.is_symlink():
        raise ConversionError("legacy_curation_store_path_unsafe")
    if final_path.exists() and wip_path.exists():
        raise ConversionError("legacy_curation_store_duplicate_output")

    completed_store = final_path if final_path.exists() else None
    active_store = completed_store or (wip_path if wip_path.exists() else None)
    if active_store is None:
        try:
            with wip_path.open("xb"):
                pass
        except FileExistsError as error:
            raise ConversionError("legacy_curation_store_path_conflict") from error
        active_store = wip_path
    if not is_regular_file(active_store):
        raise ConversionError("legacy_curation_store_path_unsafe")

    readonly = completed_store is not None
    connection = open_store(active_store, readonly=readonly)
    try:
        if not readonly:
            initialize_store(
                connection,
                selection=selection,
                backup_set_id=backup_set_id,
                operation_sha256=operation_sha256,
                b3_stage_operation_sha256=b3_stage_operation_sha256,
                b3_workspace_operation_sha256=b3_workspace_operation_sha256,
                operations=operations,
            )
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
        complete = state["status"] == "complete"
        if complete:
            validate_history_store_schema(connection)
            validate_history_table_definitions(archive_connection, connection)
            validate_complete_store(connection, state, operations)
        elif readonly:
            raise ConversionError("legacy_curation_store_state_invalid")

        if not complete:
            existing_source_tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'"
                )
            } - {
                "legacy_curation_history_imports",
                "legacy_curation_history_tables",
                "legacy_curation_history_row_hashes",
            }
            if existing_source_tables:
                raise ConversionError("legacy_curation_partial_store_conflict")
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("PRAGMA defer_foreign_keys = ON")
            copy_history_table_schema(archive_connection, connection)
            validate_history_table_definitions(archive_connection, connection)

            total_rows = 0
            primary_rows = 0
            dependency_rows = 0
            for operation in operations:
                _emit_progress(
                    callback,
                    phase="table_started",
                    selection=selection,
                    source_table=operation.source_table,
                    rows_completed=0,
                    rows_total=operation.source_row_count,
                    workspaces_completed=workspaces_completed,
                    workspaces_total=workspaces_total,
                )
                count = copy_table_rows(
                    source=archive_connection,
                    target=connection,
                    ledger=ledger,
                    selection=selection,
                    backup_set_id=backup_set_id,
                    operation=operation,
                    callback=callback,
                    workspaces_completed=workspaces_completed,
                    workspaces_total=workspaces_total,
                )
                total_rows += count
                if operation.source_table in PRIMARY_TABLES:
                    primary_rows += count
                else:
                    dependency_rows += count
                _emit_progress(
                    callback,
                    phase="table_complete",
                    selection=selection,
                    source_table=operation.source_table,
                    rows_completed=count,
                    rows_total=operation.source_row_count,
                    workspaces_completed=workspaces_completed,
                    workspaces_total=workspaces_total,
                )

            if (
                total_rows != int(state["row_count"])
                or primary_rows != int(state["primary_row_count"])
                or dependency_rows != int(state["dependency_row_count"])
            ):
                raise ConversionError("legacy_curation_row_count_mismatch")
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ConversionError("legacy_curation_fk_violation")
            connection.execute(
                """UPDATE legacy_curation_history_imports
                   SET status='complete', completed_at=? WHERE singleton=1""",
                (datetime.now(UTC).isoformat(timespec="seconds"),),
            )
            install_history_immutability(connection)
            connection.commit()
            state = read_store_state(connection)
            validate_complete_store(connection, state, operations)
    except BaseException:
        if not readonly and connection.in_transaction:
            connection.rollback()
        raise
    finally:
        connection.close()

    if completed_store is None:
        if final_path.exists():
            raise ConversionError("legacy_curation_store_output_conflict")
        try:
            wip_path.replace(final_path)
        except OSError as error:
            raise ConversionError("legacy_curation_store_publish_failed") from error
    _emit_progress(
        callback,
        phase="workspace_complete",
        selection=selection,
        source_table=None,
        rows_completed=int(state["row_count"]),
        rows_total=int(state["row_count"]),
        workspaces_completed=workspaces_completed + 1,
        workspaces_total=workspaces_total,
    )
    return {
        "workspace_id": selection.workspace_id,
        "table_count": int(state["table_count"]),
        "row_count": int(state["row_count"]),
        "primary_table_count": int(state["primary_table_count"]),
        "primary_row_count": int(state["primary_row_count"]),
        "dependency_table_count": int(state["dependency_table_count"]),
        "dependency_row_count": int(state["dependency_row_count"]),
        "reused": complete,
    }


def _emit_progress(
    callback: ProgressCallback | None,
    *,
    phase: Literal["workspace_complete", "table_started", "table_complete"],
    selection: ArchiveSelection,
    source_table: str | None,
    rows_completed: int,
    rows_total: int,
    workspaces_completed: int,
    workspaces_total: int,
) -> None:
    if callback is None:
        return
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
