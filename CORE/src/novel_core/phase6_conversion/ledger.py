"""Versioned operation-state and redacted table-summary ledger helpers."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from novel_core.phase6_backup.models import atomic_write_json, ensure_safe_child
from novel_core.phase6_conversion.models import (
    ConversionError,
    TablePlan,
    report_counts,
)


def _upsert_operation(
    ledger: sqlite3.Connection,
    op_id: str,
    plan: TablePlan,
    request: dict[str, Any],
) -> None:
    selection = plan.selection
    identity = (
        str(request["backup_set_id"]),
        selection.workspace_id,
        selection.project_uuid,
        plan.source_table,
        plan.target_store,
        plan.transform_version,
    )
    existing = ledger.execute(
        "SELECT backup_set_id, workspace_id, archive_project_uuid, source_table, "
        "target_store, transform_version, source_sha256, source_row_count, "
        "target_candidate_count FROM operations WHERE operation_id=?",
        (op_id,),
    ).fetchone()
    expected = (
        *identity,
        plan.source_sha256,
        plan.source_row_count,
        plan.target_candidate_count,
    )
    if existing is not None and tuple(existing) != expected:
        raise ConversionError("operation_input_identity_changed")
    if existing is None:
        ledger.execute(
            "INSERT INTO operations (operation_id, backup_set_id, workspace_id, "
            "archive_project_uuid, source_table, target_store, transform_version, "
            "source_sha256, source_row_count, target_candidate_count, "
            "status, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'applying', ?)",
            (
                op_id,
                *identity,
                plan.source_sha256,
                plan.source_row_count,
                plan.target_candidate_count,
                _utc_now(),
            ),
        )
    else:
        ledger.execute(
            "UPDATE operations SET status='applying', reason=NULL, updated_at=? "
            "WHERE operation_id=? AND status!='complete'",
            (_utc_now(), op_id),
        )
    ledger.commit()


def _finish_operation(ledger: sqlite3.Connection, op_id: str, plan: TablePlan) -> None:
    counts = ledger.execute(
        "SELECT count(*), "
        "sum(CASE WHEN transform_status='projected' THEN 1 ELSE 0 END), "
        "sum(CASE WHEN transform_status='unprojected_legacy_preserved' "
        "THEN 1 ELSE 0 END) "
        "FROM row_crosswalk WHERE operation_id=?",
        (op_id,),
    ).fetchone()
    total = int(counts[0])
    projected = int(counts[1] or 0)
    unprojected = int(counts[2] or 0)
    if total != plan.source_row_count:
        raise ConversionError("crosswalk_operation_row_count_mismatch")
    ledger.execute(
        "UPDATE operations SET projected_count=?, unprojected_count=?, "
        "status='complete', "
        "reason=?, updated_at=? WHERE operation_id=?",
        (
            projected,
            unprojected,
            None if unprojected == 0 else "unmapped_legacy_rows_preserved",
            _utc_now(),
            op_id,
        ),
    )
    ledger.commit()


def _write_conversion_report(
    stage: Path, request: dict[str, Any], plans: tuple[TablePlan, ...]
) -> None:
    counts = report_counts(plans)
    report = _conversion_report(
        backup_set_id=str(request["backup_set_id"]),
        database_count=len(request["archive_selections"]),
        table_count=counts["table_count"],
        table_summaries=counts["table_summaries"],
        source_row_count=counts["source_row_count"],
        target_candidate_count=counts["target_candidate_count"],
        projected_count=counts["projected_count"],
        unprojected_count=counts["unprojected_count"],
        operation_count=counts["operation_count"],
    )
    atomic_write_json(ensure_safe_child(stage, "conversion-report.json"), report)


def _conversion_report(
    *,
    backup_set_id: str,
    database_count: int,
    table_count: int,
    table_summaries: list[dict[str, Any]],
    source_row_count: int,
    target_candidate_count: int,
    projected_count: int,
    unprojected_count: int,
    operation_count: int,
) -> dict[str, Any]:
    return {
        "report_version": 1,
        "status": "complete",
        "backup_set_id": backup_set_id,
        "archive_database_count": database_count,
        "table_count": table_count,
        "table_summaries": table_summaries,
        "operation_count": operation_count,
        "source_row_count": source_row_count,
        "target_candidate_count": target_candidate_count,
        "projected_count": projected_count,
        "unprojected_count": unprojected_count,
        "full_parity": False,
    }


def _table_summaries_from_operations(
    operations: list[sqlite3.Row],
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, int]] = {}
    for row in operations:
        summary = grouped.setdefault(
            str(row[0]),
            {
                "source_row_count": 0,
                "target_candidate_count": 0,
                "projected_count": 0,
                "unprojected_count": 0,
            },
        )
        summary["source_row_count"] += int(row[2])
        summary["target_candidate_count"] += int(row[3])
        summary["projected_count"] += int(row[4])
        summary["unprojected_count"] += int(row[5])
    result: list[dict[str, Any]] = []
    for table, counts in sorted(grouped.items()):
        if counts["source_row_count"] == 0:
            status = "empty_preserved"
        elif counts["projected_count"] == 0:
            status = "unprojected_legacy_preserved"
        elif counts["unprojected_count"] == 0:
            status = "projected"
        else:
            status = "projected_subset"
        result.append({"source_table": table, **counts, "status": status})
    return result


def _mark_failed_operations(path: Path, code: str) -> None:
    try:
        if not path.is_file() or path.is_symlink():
            return
        with closing(sqlite3.connect(path, timeout=5.0)) as ledger:
            ledger.execute(
                "UPDATE operations SET status='failed', reason=?, updated_at=? "
                "WHERE status='applying'",
                (code, _utc_now()),
            )
            ledger.commit()
    except sqlite3.DatabaseError:
        return


def _error_code(error: BaseException) -> str:
    if isinstance(error, ConversionError):
        return error.code
    return "conversion_interrupted_or_failed"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
