"""Import old classification and semantic evidence into isolated workspace stores."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from novel_core.phase6_backup.models import (
    BackupError,
    ensure_no_links,
    ensure_safe_child,
    is_regular_file,
    load_json,
    sha256_file,
)
from novel_core.phase6_conversion.legacy_classification_semantic_history_schema import (
    LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_STATE_FILE,
    PRIMARY_TABLES,
    TABLE_ORDER,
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
    write_stage_state,
)
from novel_core.phase6_conversion.legacy_source_history import _validate_copy_identity
from novel_core.phase6_conversion.models import ArchiveSelection, ConversionError
from novel_core.phase6_conversion.source import select_archives
from novel_core.phase6_conversion.stage import (
    _make_request,
    _open_ledger_readonly,
    _resolve_output,
)

from .legacy_classification_semantic_history_workspace import import_workspace


def import_legacy_classification_semantic_history_stage(
    *,
    source_stage: Path,
    conversion_stage: Path,
    output_stage_copy: Path,
    selections: dict[str, str],
    progress_callback: LegacyParseHistoryProgressCallback | None = None,
) -> dict[str, Any]:
    """Copy the approved legacy classifier/semantic closure into B3 stores.

    B1 source and B2 conversion stages are read only. Each selected workspace
    is published as a separate immutable SQLite database in ``output_stage_copy``.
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
        code = (
            "legacy_classification_semantic_fk_violation"
            if error.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY
            else "legacy_classification_semantic_constraint_violation"
        )
        raise ConversionError(code) from error
    except (
        BackupError,
        OSError,
        RuntimeError,
        sqlite3.DatabaseError,
        ValueError,
        TypeError,
    ) as error:
        raise ConversionError("legacy_classification_semantic_import_failed") from error


def _import_stage(
    *,
    source_stage: Path,
    conversion_stage: Path,
    output_stage_copy: Path,
    selections: dict[str, str],
    progress_callback: LegacyParseHistoryProgressCallback | None,
) -> dict[str, Any]:
    verified = _read_source_manifest(source_stage)
    selected = select_archives(verified, selections, verify_database_hash=False)
    original = _resolve_output(conversion_stage)
    target = _resolve_output(output_stage_copy)
    source_root = Path(verified["stage"])
    if (
        target == original
        or target == source_root
        or original == source_root
        or target.is_relative_to(original)
        or original.is_relative_to(target)
        or target.is_relative_to(source_root)
        or source_root.is_relative_to(target)
    ):
        raise ConversionError(
            "legacy_classification_semantic_output_copy_overlaps_source"
        )

    request = _make_request(verified, selected)
    _validate_copy_identity(original, target, request)
    backup_set_id = str(verified["manifest"]["backup_set_id"])
    source_manifest_sha256 = str(verified["manifest_sha256"])
    b1_state = validate_b1_history_marker(target, backup_set_id, len(selected))
    ledger_path = ensure_safe_child(original, "migration-ledger.sqlite3")
    if not ledger_path.is_file() or ledger_path.is_symlink():
        raise ConversionError("legacy_classification_semantic_b2_ledger_missing")

    plans_by_asset: dict[str, tuple[LegacyParseHistoryTableOperation, ...]] = {}
    with closing(_open_ledger_readonly(ledger_path)) as ledger:
        validate_ledger_header(ledger, request)
        for selection in selected:
            if not set(TABLE_ORDER).issubset(selection.expected_table_counts):
                raise ConversionError(
                    "legacy_classification_semantic_inventory_incomplete"
                )
            plans_by_asset[selection.asset_id] = load_table_operations(
                ledger,
                selection,
                backup_set_id,
                table_order=TABLE_ORDER,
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
            state_file=LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_STATE_FILE,
        )

        summaries: list[dict[str, Any]] = []
        table_count = 0
        row_count = 0
        primary_table_count = 0
        primary_row_count = 0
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
            summary = import_workspace(
                output_stage=target,
                ledger=ledger,
                selection=selection,
                operations=operations,
                backup_set_id=backup_set_id,
                operation_sha256=stage_operation_hash(
                    backup_set_id=backup_set_id,
                    source_manifest_sha256=source_manifest_sha256,
                    request=request,
                    b1_history_operation_sha256=str(b1_state["operation_sha256"]),
                    selected=(selection,),
                    plans_by_asset={selection.asset_id: operations},
                ),
                callback=progress_callback,
                workspaces_completed=completed,
                workspaces_total=len(selected),
            )
            summaries.append(summary)
            table_count += len(operations)
            row_count += int(summary["row_count"])
            primary_table_count += sum(
                item.source_table in PRIMARY_TABLES for item in operations
            )
            primary_row_count += int(summary["primary_row_count"])

    dependency_table_count = table_count - primary_table_count
    dependency_row_count = row_count - primary_row_count
    extra_counts = {
        "primary_table_count": primary_table_count,
        "primary_row_count": primary_row_count,
        "dependency_table_count": dependency_table_count,
        "dependency_row_count": dependency_row_count,
    }
    write_stage_state(
        target,
        operation_sha256=operation_sha256,
        backup_set_id=backup_set_id,
        status="complete",
        archive_count=len(selected),
        table_count=table_count,
        row_count=row_count,
        state_file=LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_STATE_FILE,
        extra_counts=extra_counts,
    )
    return {
        "status": "complete",
        "backup_set_id": backup_set_id,
        "workspace_count": len(selected),
        "table_count": table_count,
        "row_count": row_count,
        "primary_table_count": primary_table_count,
        "primary_row_count": primary_row_count,
        "dependency_table_count": dependency_table_count,
        "dependency_row_count": dependency_row_count,
        "full_parity": False,
        "workspaces": summaries,
    }


def _read_source_manifest(source_stage: Path) -> dict[str, Any]:
    try:
        raw = Path(source_stage).expanduser()
        ensure_no_links(raw)
        resolved = raw.resolve(strict=True)
        if not resolved.is_dir():
            raise ConversionError("legacy_classification_semantic_source_stage_invalid")
        manifest_path = ensure_safe_child(resolved, "backup-manifest.json")
        if not is_regular_file(manifest_path):
            raise ConversionError("legacy_classification_semantic_manifest_missing")
        manifest = load_json(manifest_path)
        if (
            manifest.get("manifest_version") != 1
            or manifest.get("status") != "complete"
            or manifest.get("valid") is not True
            or not isinstance(manifest.get("backup_set_id"), str)
        ):
            raise ConversionError("legacy_classification_semantic_source_stage_invalid")
        return {
            "stage": resolved,
            "manifest": manifest,
            "manifest_sha256": sha256_file(manifest_path)[1],
            "checks": {},
        }
    except ConversionError:
        raise
    except (BackupError, OSError, RuntimeError, ValueError, TypeError) as error:
        raise ConversionError(
            "legacy_classification_semantic_source_stage_invalid"
        ) from error


def _emit_progress(
    callback: LegacyParseHistoryProgressCallback | None,
    *,
    phase: Literal["workspace_started"],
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
