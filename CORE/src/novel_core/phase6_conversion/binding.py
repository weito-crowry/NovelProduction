"""Verify a conversion ledger against its immutable B1 source stage."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from novel_core.phase6_backup.models import ensure_safe_child, load_json
from novel_core.phase6_conversion.models import ConversionError, TablePlan, operation_id
from novel_core.phase6_conversion.source import (
    open_readonly,
    select_archives,
    table_columns_and_primary_key,
    table_rows,
    verify_backup_stage,
)
from novel_core.phase6_conversion.stage import (
    _make_request,
    _open_ledger_readonly,
    _resolve_output,
    _verify_target_artifact,
)


def verify_conversion_source_binding(
    *, source_stage: Path, output_stage: Path
) -> dict[str, Any]:
    """Recheck every ledger operation and row against the verified B1 source."""
    from novel_core.phase6_conversion.operations import (
        _build_plans,
        verify_conversion_stage,
    )

    verified = verify_backup_stage(source_stage)
    output = _resolve_output(output_stage)
    request = load_json(ensure_safe_child(output, "request.json"))
    selections_value = request.get("archive_selections")
    if not isinstance(selections_value, list):
        raise ConversionError("conversion_request_invalid")
    selections: dict[str, str] = {}
    for item in selections_value:
        if not isinstance(item, dict):
            raise ConversionError("conversion_request_invalid")
        asset_id = item.get("asset_id")
        workspace_id = item.get("workspace_id")
        if not isinstance(asset_id, str) or not isinstance(workspace_id, str):
            raise ConversionError("conversion_request_invalid")
        if asset_id in selections:
            raise ConversionError("conversion_request_invalid")
        selections[asset_id] = workspace_id
    selected = select_archives(verified, selections)
    if _make_request(verified, selected) != request:
        raise ConversionError("conversion_stage_source_mismatch")

    output_report = verify_conversion_stage(output)
    plans = _build_plans(selected)
    ledger_path = ensure_safe_child(output, "migration-ledger.sqlite3")
    with closing(_open_ledger_readonly(ledger_path)) as ledger:
        operation_rows = ledger.execute(
            "SELECT operation_id, backup_set_id, workspace_id, archive_project_uuid, "
            "source_table, target_store, transform_version, source_sha256, "
            "source_row_count, target_candidate_count, projected_count, "
            "unprojected_count, status, reason FROM operations"
        ).fetchall()
        if len(operation_rows) != len(plans):
            raise ConversionError("conversion_operation_inventory_mismatch")
        by_id = {str(row[0]): row for row in operation_rows}
        expected_rows = 0
        for plan in plans:
            selection = plan.selection
            op_id = operation_id(
                backup_set_id=str(request["backup_set_id"]),
                stable_workspace_id=selection.workspace_id,
                legacy_project_uuid=selection.project_uuid,
                source_table=plan.source_table,
                target_store=plan.target_store,
                transform_version=plan.transform_version,
            )
            operation = by_id.get(op_id)
            expected_projected = plan.projected_count
            expected_unprojected = plan.source_row_count - expected_projected
            expected_reason = (
                None if expected_unprojected == 0 else "unmapped_legacy_rows_preserved"
            )
            expected_operation = (
                op_id,
                str(request["backup_set_id"]),
                selection.workspace_id,
                selection.project_uuid,
                plan.source_table,
                plan.target_store,
                plan.transform_version,
                plan.source_sha256,
                plan.source_row_count,
                plan.target_candidate_count,
                expected_projected,
                expected_unprojected,
                "complete",
                expected_reason,
            )
            if operation is None or tuple(operation) != expected_operation:
                raise ConversionError("conversion_operation_source_mismatch")
            _verify_operation_crosswalk(ledger, op_id, plan, output)
            expected_rows += plan.source_row_count
        if expected_rows != int(output_report["source_row_count"]):
            raise ConversionError("crosswalk_source_row_count_mismatch")
    return {**output_report, "source_stage": "verified"}


def _verify_operation_crosswalk(
    ledger: sqlite3.Connection, op_id: str, plan: TablePlan, output_stage: Path
) -> None:
    from novel_core.phase6_conversion.operations import _row_crosswalk_state

    count = int(
        ledger.execute(
            "SELECT count(*) FROM row_crosswalk WHERE operation_id=?", (op_id,)
        ).fetchone()[0]
    )
    if count != plan.source_row_count:
        raise ConversionError("crosswalk_operation_row_count_mismatch")
    with closing(open_readonly(plan.selection.database_path)) as source_connection:
        _, primary_key = table_columns_and_primary_key(
            source_connection, plan.source_table
        )
        for row in table_rows(source_connection, plan.source_table):
            legacy_pk, source_hash, target_key, status, reason, artifact = (
                _row_crosswalk_state(plan, plan.selection, row, primary_key)
            )
            stored = ledger.execute(
                "SELECT operation_id, target_store, target_key_json, transform_status, "
                "reason, source_hash, row_count FROM row_crosswalk "
                "WHERE workspace_id=? AND archive_uuid=? AND source_table=? "
                "AND legacy_pk_json=?",
                (
                    plan.selection.workspace_id,
                    plan.selection.project_uuid,
                    plan.source_table,
                    legacy_pk,
                ),
            ).fetchone()
            expected = (
                op_id,
                plan.target_store,
                target_key,
                status,
                reason,
                source_hash,
                1,
            )
            if stored is None or tuple(stored) != expected:
                raise ConversionError("crosswalk_row_source_mismatch")
            if status == "projected":
                if artifact is None:
                    raise ConversionError("projected_source_artifact_missing")
                _verify_target_artifact(
                    output_stage, plan.selection.workspace_id, artifact
                )
