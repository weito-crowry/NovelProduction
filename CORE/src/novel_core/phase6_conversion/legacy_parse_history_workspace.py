"""One-workspace transaction for the isolated legacy parse store."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from novel_core.internal_archive_source_store import InternalArchiveSourceStore
from novel_core.phase6_backup.models import ensure_safe_child, is_regular_file
from novel_core.phase6_conversion.legacy_parse_history_models import (
    LegacyParseHistoryProgressCallback,
    LegacyParseHistoryTableOperation,
)
from novel_core.phase6_conversion.legacy_parse_history_rows import (
    copy_or_verify_table,
    emit_progress,
    initialize_store,
    open_store,
    read_store_state,
    validate_store_counts,
    validate_store_identity,
)
from novel_core.phase6_conversion.legacy_parse_history_schema import (
    LEGACY_PARSE_HISTORY_DATABASE,
    LEGACY_PARSE_HISTORY_WIP_DATABASE,
    copy_legacy_table_schema,
    install_legacy_history_immutability,
    validate_legacy_parse_schema,
    validate_legacy_table_definitions,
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
    progress_callback: LegacyParseHistoryProgressCallback | None,
    workspaces_completed: int,
    workspaces_total: int,
) -> dict[str, Any]:
    workspace_root = ensure_safe_child(
        output_stage, f"internal/workspaces/{selection.workspace_id}"
    )
    b1_store = InternalArchiveSourceStore.open_readonly(workspace_root)
    if b1_store.workspace_id != selection.workspace_id:
        raise ConversionError("legacy_parse_b1_workspace_mismatch")
    with closing(open_readonly(b1_store.database_path)) as b1_connection:
        _validate_b1_batch(
            b1_connection,
            selection=selection,
            backup_set_id=backup_set_id,
        )
        archive_connection = open_readonly(selection.database_path)
        try:
            validate_legacy_parse_schema(archive_connection)
            return _import_workspace_rows(
                archive_connection=archive_connection,
                b1_connection=b1_connection,
                raw_root=b1_store.raw_root,
                workspace_root=workspace_root,
                output_stage=output_stage,
                ledger=ledger,
                selection=selection,
                operations=operations,
                backup_set_id=backup_set_id,
                operation_sha256=operation_sha256,
                progress_callback=progress_callback,
                workspaces_completed=workspaces_completed,
                workspaces_total=workspaces_total,
            )
        finally:
            archive_connection.close()


def _validate_b1_batch(
    connection: sqlite3.Connection,
    *,
    selection: ArchiveSelection,
    backup_set_id: str,
) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None or int(version[0]) != 4:
        raise ConversionError("legacy_parse_b1_store_version_invalid")
    row = connection.execute(
        """SELECT source_database_sha256, seed_count, fetch_count
           FROM legacy_source_history_batches
           WHERE archive_workspace_id=? AND archive_project_uuid=?
             AND backup_set_id=?""",
        (selection.workspace_id, selection.project_uuid, backup_set_id),
    ).fetchone()
    seed_count = int(selection.expected_table_counts.get("source_seeds", -1))
    fetch_count = int(selection.expected_table_counts.get("fetch_records", -1))
    if (
        row is None
        or str(row[0]) != selection.database_sha256
        or int(row[1]) != seed_count
        or int(row[2]) != fetch_count
    ):
        raise ConversionError("legacy_parse_b1_batch_mismatch")
    history_count = connection.execute(
        """SELECT COUNT(*) FROM legacy_fetch_records
           WHERE archive_workspace_id=? AND project_id=? AND backup_set_id=?""",
        (selection.workspace_id, selection.project_uuid, backup_set_id),
    ).fetchone()
    if history_count is None or int(history_count[0]) != fetch_count:
        raise ConversionError("legacy_parse_b1_fetch_count_mismatch")


def _import_workspace_rows(
    *,
    archive_connection: sqlite3.Connection,
    b1_connection: sqlite3.Connection,
    raw_root: Path,
    workspace_root: Path,
    output_stage: Path,
    ledger: sqlite3.Connection,
    selection: ArchiveSelection,
    operations: tuple[LegacyParseHistoryTableOperation, ...],
    backup_set_id: str,
    operation_sha256: str,
    progress_callback: LegacyParseHistoryProgressCallback | None,
    workspaces_completed: int,
    workspaces_total: int,
) -> dict[str, Any]:
    final_path = ensure_safe_child(workspace_root, LEGACY_PARSE_HISTORY_DATABASE)
    wip_path = ensure_safe_child(workspace_root, LEGACY_PARSE_HISTORY_WIP_DATABASE)
    if final_path.is_symlink() or wip_path.is_symlink():
        raise ConversionError("legacy_parse_store_path_unsafe")
    if final_path.exists() and wip_path.exists():
        raise ConversionError("legacy_parse_store_duplicate_output")

    completed_store = final_path if final_path.exists() else None
    active_store = completed_store or (wip_path if wip_path.exists() else None)
    if active_store is None:
        state_path = ensure_safe_child(output_stage, "legacy-parse-history-import.json")
        if not is_regular_file(state_path):
            raise ConversionError("legacy_parse_state_missing")
        try:
            with wip_path.open("xb"):
                pass
        except FileExistsError as error:
            raise ConversionError("legacy_parse_store_path_conflict") from error
        active_store = wip_path

    if not is_regular_file(active_store):
        raise ConversionError("legacy_parse_store_path_unsafe")
    readonly = completed_store is not None
    connection = open_store(active_store, readonly=readonly)
    try:
        if not readonly:
            initialize_store(
                connection,
                selection=selection,
                backup_set_id=backup_set_id,
                operation_sha256=operation_sha256,
                operations=operations,
            )
        state = read_store_state(connection)
        validate_store_identity(
            connection,
            state,
            selection=selection,
            backup_set_id=backup_set_id,
            operation_sha256=operation_sha256,
            operations=operations,
        )
        complete = state["status"] == "complete"
        if complete:
            validate_legacy_parse_schema(connection, expected_user_version=1)
            validate_store_counts(connection, state, operations)
            _validate_immutability_triggers(connection)
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ConversionError("legacy_parse_fk_violation")
        elif readonly:
            raise ConversionError("legacy_parse_store_state_invalid")

        if not complete:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE")
            copy_legacy_table_schema(archive_connection, connection)
        validate_legacy_table_definitions(archive_connection, connection)

        total_rows = 0
        for operation in operations:
            emit_progress(
                progress_callback,
                phase="table_started",
                selection=selection,
                source_table=operation.source_table,
                rows_completed=0,
                rows_total=operation.source_row_count,
                workspaces_completed=workspaces_completed,
                workspaces_total=workspaces_total,
            )
            count = copy_or_verify_table(
                archive_connection=archive_connection,
                b1_connection=b1_connection,
                raw_root=raw_root,
                target=connection,
                ledger=ledger,
                selection=selection,
                backup_set_id=backup_set_id,
                operation=operation,
                insert_rows=not complete,
                progress_callback=progress_callback,
                workspaces_completed=workspaces_completed,
                workspaces_total=workspaces_total,
            )
            total_rows += count
            emit_progress(
                progress_callback,
                phase="table_complete",
                selection=selection,
                source_table=operation.source_table,
                rows_completed=count,
                rows_total=operation.source_row_count,
                workspaces_completed=workspaces_completed,
                workspaces_total=workspaces_total,
            )

        expected_rows = sum(operation.source_row_count for operation in operations)
        if total_rows != expected_rows:
            raise ConversionError("legacy_parse_workspace_row_count_mismatch")
        if not complete:
            if connection.execute("PRAGMA foreign_key_check").fetchall():
                raise ConversionError("legacy_parse_fk_violation")
            connection.execute(
                """UPDATE legacy_parse_history_imports
                   SET status='complete', completed_at=? WHERE singleton=1""",
                (datetime.now(UTC).isoformat(timespec="seconds"),),
            )
            install_legacy_history_immutability(connection)
            connection.commit()
            state = read_store_state(connection)
            validate_store_counts(connection, state, operations)
    except BaseException:
        if not readonly and connection.in_transaction:
            connection.rollback()
        raise
    finally:
        connection.close()

    if completed_store is None:
        if final_path.exists():
            raise ConversionError("legacy_parse_store_output_conflict")
        try:
            wip_path.rename(final_path)
        except OSError as error:
            raise ConversionError("legacy_parse_store_publish_failed") from error
    return {
        "workspace_id": selection.workspace_id,
        "table_count": len(operations),
        "row_count": total_rows,
        "reused": complete,
    }


def _validate_immutability_triggers(connection: sqlite3.Connection) -> None:
    expected = {
        f"legacy_parse_immutable_{table}_{action}"
        for table in (
            "projects",
            "raw_artifacts",
            "boards",
            "aggregate_articles",
            "fetch_records",
            "threads",
            "parse_records",
            "posts",
            "thread_observations",
            "post_observations",
            "listed_posts",
            "article_observations",
            "source_link_candidates",
            "parse_diagnostics",
            "post_references",
            "legacy_parse_history_tables",
            "legacy_parse_history_row_hashes",
            "legacy_parse_history_imports",
        )
        for action in ("update", "delete")
    }
    actual = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger'"
        )
        if str(row[0]).startswith("legacy_parse_immutable_")
    }
    if actual != expected:
        raise ConversionError("legacy_parse_immutability_triggers_invalid")
