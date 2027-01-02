"""Import old AAArchive curation history into independent B4 workspace stores."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from novel_core.phase6_backup.models import (
    BackupError,
    canonical_json_bytes,
    ensure_no_links,
    ensure_safe_child,
    is_regular_file,
    load_json,
    sha256_file,
)
from novel_core.phase6_conversion.legacy_classification_semantic_history_rows import (
    open_store as open_b3_store,
)
from novel_core.phase6_conversion.legacy_classification_semantic_history_schema import (
    LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_DATABASE,
    LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_SCHEMA_VERSION,
    LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_STATE_FILE,
)
from novel_core.phase6_conversion.legacy_classification_semantic_history_schema import (
    PRIMARY_TABLES as B3_PRIMARY_TABLES,
)
from novel_core.phase6_conversion.legacy_classification_semantic_history_schema import (
    TABLE_ORDER as B3_TABLE_ORDER,
)
from novel_core.phase6_conversion.legacy_curation_history_schema import (
    LEGACY_CURATION_HISTORY_STATE_FILE,
    PRIMARY_TABLES,
    TABLE_ORDER,
)
from novel_core.phase6_conversion.legacy_curation_history_workspace import (
    import_workspace,
)
from novel_core.phase6_conversion.legacy_parse_history_models import (
    LegacyParseHistoryProgress,
    LegacyParseHistoryProgressCallback,
    LegacyParseHistoryTableOperation,
)
from novel_core.phase6_conversion.legacy_parse_history_stage_support import (
    load_table_operations,
    validate_b1_history_marker,
    validate_ledger_header,
    write_stage_state,
)
from novel_core.phase6_conversion.legacy_source_history import _validate_copy_identity
from novel_core.phase6_conversion.models import (
    ArchiveSelection,
    ConversionError,
)
from novel_core.phase6_conversion.source import select_archives
from novel_core.phase6_conversion.stage import (
    _make_request,
    _open_ledger_readonly,
    _resolve_output,
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def import_legacy_curation_history_stage(
    *,
    source_stage: Path,
    conversion_stage: Path,
    output_stage_copy: Path,
    selections: dict[str, str],
    progress_callback: LegacyParseHistoryProgressCallback | None = None,
) -> dict[str, Any]:
    """Copy the approved curation tables and their exact FK ancestor closure.

    B1 source stores, the B2 conversion stage, and the B3 stores are read only.
    Each selected workspace is published to its own immutable SQLite file.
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
            "legacy_curation_fk_violation"
            if error.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY
            else "legacy_curation_constraint_violation"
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
        raise ConversionError("legacy_curation_import_failed") from error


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
        raise ConversionError("legacy_curation_output_copy_overlaps_source")

    request = _make_request(verified, selected)
    _validate_copy_identity(original, target, request)
    backup_set_id = str(verified["manifest"]["backup_set_id"])
    source_manifest_sha256 = str(verified["manifest_sha256"])
    b1_state = validate_b1_history_marker(target, backup_set_id, len(selected))
    b3_stage_operation_sha256, b3_workspace_hashes = _validate_b3_completion(
        target, selected, backup_set_id
    )

    ledger_path = ensure_safe_child(original, "migration-ledger.sqlite3")
    if not ledger_path.is_file() or ledger_path.is_symlink():
        raise ConversionError("legacy_curation_b2_ledger_missing")

    plans_by_asset: dict[str, tuple[LegacyParseHistoryTableOperation, ...]] = {}
    with closing(_open_ledger_readonly(ledger_path)) as ledger:
        validate_ledger_header(ledger, request)
        for selection in selected:
            if not set(TABLE_ORDER).issubset(selection.expected_table_counts):
                raise ConversionError("legacy_curation_inventory_incomplete")
            plans_by_asset[selection.asset_id] = load_table_operations(
                ledger,
                selection,
                backup_set_id,
                table_order=TABLE_ORDER,
            )

        operation_sha256 = _stage_operation_hash(
            backup_set_id=backup_set_id,
            source_manifest_sha256=source_manifest_sha256,
            request=request,
            b1_history_operation_sha256=str(b1_state["operation_sha256"]),
            b3_stage_operation_sha256=b3_stage_operation_sha256,
            selected=selected,
            plans_by_asset=plans_by_asset,
            b3_workspace_hashes=b3_workspace_hashes,
        )
        write_stage_state(
            target,
            operation_sha256=operation_sha256,
            backup_set_id=backup_set_id,
            status="in_progress",
            state_file=LEGACY_CURATION_HISTORY_STATE_FILE,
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
            workspace_operation_sha256 = _workspace_operation_hash(
                backup_set_id=backup_set_id,
                selection=selection,
                operations=operations,
                b1_history_operation_sha256=str(b1_state["operation_sha256"]),
                b3_stage_operation_sha256=b3_stage_operation_sha256,
                b3_workspace_operation_sha256=b3_workspace_hashes[
                    selection.workspace_id
                ],
            )
            summary = import_workspace(
                output_stage=target,
                ledger=ledger,
                selection=selection,
                operations=operations,
                backup_set_id=backup_set_id,
                operation_sha256=workspace_operation_sha256,
                b3_stage_operation_sha256=b3_stage_operation_sha256,
                b3_workspace_operation_sha256=b3_workspace_hashes[
                    selection.workspace_id
                ],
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
        state_file=LEGACY_CURATION_HISTORY_STATE_FILE,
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


def _validate_b3_completion(
    output_stage: Path,
    selected: tuple[ArchiveSelection, ...],
    backup_set_id: str,
) -> tuple[str, dict[str, str]]:
    marker_path = ensure_safe_child(
        output_stage, LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_STATE_FILE
    )
    if not is_regular_file(marker_path):
        raise ConversionError("legacy_curation_b3_marker_missing")
    marker = load_json(marker_path)
    archive_count = len(selected)
    stage_operation_sha256 = (
        marker.get("operation_sha256") if isinstance(marker, dict) else None
    )
    if (
        not isinstance(marker, dict)
        or marker.get("schema_version")
        != LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_SCHEMA_VERSION
        or marker.get("status") != "complete"
        or marker.get("backup_set_id") != backup_set_id
        or marker.get("archive_count") != archive_count
        or not isinstance(stage_operation_sha256, str)
        or _SHA256.fullmatch(stage_operation_sha256) is None
    ):
        raise ConversionError("legacy_curation_b3_marker_mismatch")
    marker_counts = {
        name: _nonnegative_count(marker.get(name))
        for name in (
            "table_count",
            "row_count",
            "primary_table_count",
            "primary_row_count",
            "dependency_table_count",
            "dependency_row_count",
        )
    }

    totals = {
        name: 0
        for name in (
            "table_count",
            "row_count",
            "primary_table_count",
            "primary_row_count",
            "dependency_table_count",
            "dependency_row_count",
        )
    }
    workspace_hashes: dict[str, str] = {}
    for selection in selected:
        try:
            store_path = ensure_safe_child(
                output_stage,
                "internal/workspaces/"
                f"{selection.workspace_id}/{LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_DATABASE}",
            )
        except (BackupError, ValueError) as error:
            raise ConversionError("legacy_curation_b3_store_path_unsafe") from error
        if not is_regular_file(store_path):
            raise ConversionError("legacy_curation_b3_store_incomplete")
        try:
            with closing(open_b3_store(store_path, readonly=True)) as connection:
                version = connection.execute("PRAGMA user_version").fetchone()
                metadata = connection.execute(
                    """SELECT schema_version, workspace_id, archive_project_uuid,
                              backup_set_id, source_database_sha256, operation_sha256,
                              status, table_count, row_count, primary_table_count,
                              primary_row_count, completed_at
                       FROM legacy_classification_semantic_history_imports
                       WHERE singleton=1"""
                ).fetchone()
        except sqlite3.DatabaseError as error:
            raise ConversionError("legacy_curation_b3_store_incomplete") from error
        if (
            version is None
            or int(version[0]) != LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_SCHEMA_VERSION
            or metadata is None
            or int(metadata[0]) != LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_SCHEMA_VERSION
            or str(metadata[1]) != selection.workspace_id
            or str(metadata[2]) != selection.project_uuid
            or str(metadata[3]) != backup_set_id
            or str(metadata[4]) != selection.database_sha256
            or not isinstance(metadata[5], str)
            or _SHA256.fullmatch(str(metadata[5])) is None
            or str(metadata[6]) != "complete"
            or metadata[11] is None
        ):
            raise ConversionError("legacy_curation_b3_store_incomplete")
        workspace_hashes[selection.workspace_id] = str(metadata[5])
        table_count = _nonnegative_count(metadata[7])
        row_count = _nonnegative_count(metadata[8])
        primary_table_count = _nonnegative_count(metadata[9])
        primary_row_count = _nonnegative_count(metadata[10])
        if table_count != len(B3_TABLE_ORDER) or primary_table_count != len(
            B3_PRIMARY_TABLES
        ):
            raise ConversionError("legacy_curation_b3_store_incomplete")
        dependency_table_count = table_count - primary_table_count
        dependency_row_count = row_count - primary_row_count
        if (
            primary_table_count > table_count
            or primary_row_count > row_count
            or dependency_table_count < 0
            or dependency_row_count < 0
        ):
            raise ConversionError("legacy_curation_b3_store_incomplete")
        for name, value in (
            ("table_count", table_count),
            ("row_count", row_count),
            ("primary_table_count", primary_table_count),
            ("primary_row_count", primary_row_count),
            ("dependency_table_count", dependency_table_count),
            ("dependency_row_count", dependency_row_count),
        ):
            totals[name] += value

    if totals != marker_counts:
        raise ConversionError("legacy_curation_b3_marker_mismatch")
    return stage_operation_sha256, workspace_hashes


def _stage_operation_hash(
    *,
    backup_set_id: str,
    source_manifest_sha256: str,
    request: dict[str, Any],
    b1_history_operation_sha256: str,
    b3_stage_operation_sha256: str,
    selected: tuple[ArchiveSelection, ...],
    plans_by_asset: dict[str, tuple[LegacyParseHistoryTableOperation, ...]],
    b3_workspace_hashes: dict[str, str],
) -> str:
    payload = {
        "phase": "phase7-b4-legacy-curation-history-v1",
        "backup_set_id": backup_set_id,
        "source_manifest_sha256": source_manifest_sha256,
        "request": request,
        "b1_history_operation_sha256": b1_history_operation_sha256,
        "b3_stage_operation_sha256": b3_stage_operation_sha256,
        "workspaces": [
            {
                "asset_id": item.asset_id,
                "workspace_id": item.workspace_id,
                "project_uuid": item.project_uuid,
                "source_database_sha256": item.database_sha256,
                "b3_workspace_operation_sha256": b3_workspace_hashes[item.workspace_id],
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


def _workspace_operation_hash(
    *,
    backup_set_id: str,
    selection: ArchiveSelection,
    operations: tuple[LegacyParseHistoryTableOperation, ...],
    b1_history_operation_sha256: str,
    b3_stage_operation_sha256: str,
    b3_workspace_operation_sha256: str,
) -> str:
    payload = [
        "phase7-b4-legacy-curation-history-v1",
        backup_set_id,
        selection.workspace_id,
        selection.project_uuid,
        selection.database_sha256,
        b1_history_operation_sha256,
        b3_stage_operation_sha256,
        b3_workspace_operation_sha256,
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


def _read_source_manifest(source_stage: Path) -> dict[str, Any]:
    try:
        raw = Path(source_stage).expanduser()
        ensure_no_links(raw)
        resolved = raw.resolve(strict=True)
        if not resolved.is_dir():
            raise ConversionError("legacy_curation_source_stage_invalid")
        manifest_path = ensure_safe_child(resolved, "backup-manifest.json")
        if not is_regular_file(manifest_path):
            raise ConversionError("legacy_curation_manifest_missing")
        manifest = load_json(manifest_path)
        if (
            manifest.get("manifest_version") != 1
            or manifest.get("status") != "complete"
            or manifest.get("valid") is not True
            or not isinstance(manifest.get("backup_set_id"), str)
        ):
            raise ConversionError("legacy_curation_source_stage_invalid")
        return {
            "stage": resolved,
            "manifest": manifest,
            "manifest_sha256": sha256_file(manifest_path)[1],
            "checks": {},
        }
    except ConversionError:
        raise
    except (BackupError, OSError, RuntimeError, ValueError, TypeError) as error:
        raise ConversionError("legacy_curation_source_stage_invalid") from error


def _nonnegative_count(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ConversionError("legacy_curation_b3_marker_invalid")
    return value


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
