"""Import legacy parse rows into independent per-workspace history stores."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from novel_core.phase6_backup.models import (
    BackupError,
    ensure_safe_child,
    path_is_within,
)
from novel_core.phase6_conversion.legacy_parse_history_models import (
    LegacyParseHistoryProgress,
    LegacyParseHistoryProgressCallback,
    LegacyParseHistoryTableOperation,
)
from novel_core.phase6_conversion.legacy_parse_history_stage_support import (
    load_table_operations,
    stage_operation_hash,
    validate_b1_history_marker,
    validate_ledger_header,
    workspace_operation_hash,
    write_stage_state,
)
from novel_core.phase6_conversion.legacy_parse_history_workspace import import_workspace
from novel_core.phase6_conversion.legacy_source_history import _validate_copy_identity
from novel_core.phase6_conversion.models import ArchiveSelection, ConversionError
from novel_core.phase6_conversion.source import select_archives, verify_backup_stage
from novel_core.phase6_conversion.stage import (
    _make_request,
    _open_ledger_readonly,
    _resolve_output,
)


def import_legacy_parse_history_stage(
    *,
    source_stage: Path,
    conversion_stage: Path,
    output_stage_copy: Path,
    selections: dict[str, str],
    progress_callback: LegacyParseHistoryProgressCallback | None = None,
) -> dict[str, Any]:
    """Preserve parse history in a separate, B1-imported copy of B2 output.

    ``conversion_stage`` is read only and supplies the B2 ledger.
    ``output_stage_copy`` is the independent B1 copy receiving one immutable
    legacy parse store under each selected workspace.
    """
    try:
        return _import_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            output_stage_copy=output_stage_copy,
            selections=selections,
            progress_callback=progress_callback,
        )
    except ConversionError:
        raise
    except sqlite3.IntegrityError as error:
        raise ConversionError("legacy_parse_history_fk_violation") from error
    except (
        BackupError,
        OSError,
        RuntimeError,
        sqlite3.DatabaseError,
        ValueError,
        TypeError,
    ) as error:
        raise ConversionError("legacy_parse_history_import_failed") from error


def _import_stage(
    *,
    source_stage: Path,
    conversion_stage: Path,
    output_stage_copy: Path,
    selections: dict[str, str],
    progress_callback: LegacyParseHistoryProgressCallback | None,
) -> dict[str, Any]:
    verified = verify_backup_stage(source_stage)
    selected = select_archives(verified, selections)
    original = _resolve_output(conversion_stage)
    target = _resolve_output(output_stage_copy)
    source_root = Path(verified["stage"])
    if (
        target == original
        or path_is_within(target, original)
        or path_is_within(original, target)
        or path_is_within(target, source_root)
        or path_is_within(source_root, target)
    ):
        raise ConversionError("legacy_parse_history_output_copy_overlaps_source")

    request = _make_request(verified, selected)
    _validate_copy_identity(original, target, request)
    backup_set_id = str(verified["manifest"]["backup_set_id"])
    source_manifest_sha256 = str(verified["manifest_sha256"])
    b1_state = validate_b1_history_marker(target, backup_set_id, len(selected))
    ledger_path = ensure_safe_child(original, "migration-ledger.sqlite3")
    if not ledger_path.is_file() or ledger_path.is_symlink():
        raise ConversionError("legacy_parse_ledger_missing")

    plans_by_asset: dict[str, tuple[LegacyParseHistoryTableOperation, ...]] = {}
    with closing(_open_ledger_readonly(ledger_path)) as ledger:
        validate_ledger_header(ledger, request)
        for selection in selected:
            plans_by_asset[selection.asset_id] = load_table_operations(
                ledger, selection, backup_set_id
            )

        operation_sha256 = stage_operation_hash(
            backup_set_id=backup_set_id,
            source_manifest_sha256=source_manifest_sha256,
            request=request,
            b1_history_operation_sha256=str(b1_state["operation_sha256"]),
            selected=selected,
            plans_by_asset=plans_by_asset,
        )
        write_stage_state(
            target,
            operation_sha256=operation_sha256,
            backup_set_id=backup_set_id,
            status="in_progress",
        )

        summaries: list[dict[str, Any]] = []
        table_count = 0
        row_count = 0
        for completed, selection in enumerate(selected):
            operations = plans_by_asset[selection.asset_id]
            workspace_rows = sum(item.source_row_count for item in operations)
            _emit_progress(
                progress_callback,
                phase="workspace_started",
                selection=selection,
                source_table=None,
                rows_completed=0,
                rows_total=workspace_rows,
                workspaces_completed=completed,
                workspaces_total=len(selected),
            )
            workspace_summary = import_workspace(
                output_stage=target,
                ledger=ledger,
                selection=selection,
                operations=operations,
                backup_set_id=backup_set_id,
                operation_sha256=workspace_operation_hash(
                    backup_set_id, selection, operations
                ),
                progress_callback=progress_callback,
                workspaces_completed=completed,
                workspaces_total=len(selected),
            )
            summaries.append(workspace_summary)
            table_count += len(operations)
            row_count += int(workspace_summary["row_count"])
            _emit_progress(
                progress_callback,
                phase="workspace_complete",
                selection=selection,
                source_table=None,
                rows_completed=int(workspace_summary["row_count"]),
                rows_total=int(workspace_summary["row_count"]),
                workspaces_completed=completed + 1,
                workspaces_total=len(selected),
            )

    write_stage_state(
        target,
        operation_sha256=operation_sha256,
        backup_set_id=backup_set_id,
        status="complete",
        archive_count=len(selected),
        table_count=table_count,
        row_count=row_count,
    )
    return {
        "status": "complete",
        "backup_set_id": backup_set_id,
        "archive_count": len(selected),
        "table_count": table_count,
        "row_count": row_count,
        "full_parity": False,
        "workspaces": summaries,
    }


def _emit_progress(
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
