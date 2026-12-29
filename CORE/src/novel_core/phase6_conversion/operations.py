"""Idempotent conversion of a verified B1 stage into a unique output stage."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from novel_core._internal_archive_source_store_support import (
    InternalArchiveStoreError,
)
from novel_core.phase6_backup.models import (
    BackupError,
    atomic_write_json,
    ensure_safe_child,
    is_regular_file,
    load_json,
    safe_relative_path,
    sha256_file,
)
from novel_core.phase6_conversion.ledger import (
    _conversion_report,
    _error_code,
    _finish_operation,
    _mark_failed_operations,
    _table_summaries_from_operations,
    _upsert_operation,
    _write_conversion_report,
)
from novel_core.phase6_conversion.models import (
    LEGACY_ONLY_STORE,
    PROJECTED_STORE,
    PROJECTED_TABLE,
    TRANSFORM_VERSION,
    ArchiveSelection,
    ConversionError,
    TablePlan,
    operation_id,
    report_counts,
)
from novel_core.phase6_conversion.source import (
    open_readonly,
    row_crosswalk_material,
    select_archives,
    table_columns_and_primary_key,
    table_fingerprint,
    table_rows,
    verify_backup_stage,
)
from novel_core.phase6_conversion.stage import (
    _assert_request_matches,
    _copy_verified_raw,
    _ensure_target_store,
    _initialize_ledger,
    _make_request,
    _open_ledger_readonly,
    _prepare_target_stores,
    _resolve_output,
    _validate_ledger_metadata,
    _validate_output_path,
    _validate_work_tree,
    _verify_output_tree,
    _verify_projected_artifacts,
    _verify_target_artifact,
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$", re.ASCII)
_BATCH_SIZE = 200


def dry_run_conversion(
    *, source_stage: Path, selections: dict[str, str]
) -> dict[str, Any]:
    verified = verify_backup_stage(source_stage)
    selected = select_archives(verified, selections)
    plans = _build_plans(selected)
    return {
        "status": "dry_run",
        "archive_database_count": len(selected),
        **report_counts(plans),
    }


def apply_conversion(
    *, source_stage: Path, output_stage: Path, selections: dict[str, str]
) -> dict[str, Any]:
    return _run_conversion(
        source_stage=source_stage,
        output_stage=output_stage,
        selections=selections,
        resume=False,
    )


def resume_conversion(
    *, source_stage: Path, output_stage: Path, selections: dict[str, str]
) -> dict[str, Any]:
    return _run_conversion(
        source_stage=source_stage,
        output_stage=output_stage,
        selections=selections,
        resume=True,
    )


def verify_conversion_stage(output_stage: Path) -> dict[str, Any]:
    """Verify output-stage integrity without proving correspondence to B1 rows."""
    stage = _resolve_output(output_stage)
    request_path = ensure_safe_child(stage, "request.json")
    ledger_path = ensure_safe_child(stage, "migration-ledger.sqlite3")
    report_path = ensure_safe_child(stage, "conversion-report.json")
    request = load_json(request_path)
    report = load_json(report_path)
    try:
        with closing(_open_ledger_readonly(ledger_path)) as ledger:
            _validate_ledger_metadata(ledger, request)
            operations = ledger.execute(
                "SELECT source_table, status, source_row_count, "
                "target_candidate_count, projected_count, unprojected_count "
                "FROM operations ORDER BY operation_id"
            ).fetchall()
            row_count = int(
                ledger.execute("SELECT count(*) FROM row_crosswalk").fetchone()[0]
            )
            if any(str(row[1]) != "complete" for row in operations):
                raise ConversionError("conversion_operation_incomplete")
            if sum(int(row[2]) for row in operations) != row_count:
                raise ConversionError("crosswalk_row_count_mismatch")
            target_candidate_count = sum(int(row[3]) for row in operations)
            projected_count = sum(int(row[4]) for row in operations)
            unprojected_count = sum(int(row[5]) for row in operations)
            table_summaries = _table_summaries_from_operations(operations)
            if projected_count + unprojected_count != row_count:
                raise ConversionError("crosswalk_status_count_mismatch")
            _verify_projected_artifacts(stage, ledger)
            expected = _conversion_report(
                backup_set_id=str(request["backup_set_id"]),
                database_count=len(request["archive_selections"]),
                table_count=len(table_summaries),
                table_summaries=table_summaries,
                source_row_count=row_count,
                target_candidate_count=target_candidate_count,
                projected_count=projected_count,
                unprojected_count=unprojected_count,
                operation_count=len(operations),
            )
            if report != expected:
                raise ConversionError("conversion_report_mismatch")
            _verify_output_tree(stage, request, ledger)
            return {
                "status": "complete",
                "archive_database_count": len(request["archive_selections"]),
                "operation_count": len(operations),
                "table_count": len(table_summaries),
                "table_summaries": table_summaries,
                "source_row_count": row_count,
                "projected_count": projected_count,
                "unprojected_count": unprojected_count,
                "full_parity": False,
            }
    except ConversionError:
        raise
    except (
        InternalArchiveStoreError,
        BackupError,
        sqlite3.DatabaseError,
        OSError,
        KeyError,
        TypeError,
        ValueError,
    ) as error:
        raise ConversionError("conversion_stage_validation_failed") from error


def verify_conversion_source_binding(
    *, source_stage: Path, output_stage: Path
) -> dict[str, Any]:
    from novel_core.phase6_conversion.binding import verify_conversion_source_binding

    return verify_conversion_source_binding(
        source_stage=source_stage, output_stage=output_stage
    )


def _run_conversion(
    *,
    source_stage: Path,
    output_stage: Path,
    selections: dict[str, str],
    resume: bool,
) -> dict[str, Any]:
    verified = verify_backup_stage(source_stage)
    selected = select_archives(verified, selections)
    plans = _build_plans(selected)
    final_path = _validate_output_path(
        verified["stage"], output_stage, allow_existing=resume
    )
    work_path = final_path.with_name(f".{final_path.name}.b2wip")
    request = _make_request(verified, selected)

    if resume:
        if final_path.exists():
            _assert_request_matches(final_path, request)
            return verify_conversion_source_binding(
                source_stage=verified["stage"], output_stage=final_path
            )
        if not work_path.is_dir():
            raise ConversionError("resume_stage_not_found")
        _assert_request_matches(work_path, request)
        _validate_work_tree(work_path)
    else:
        if final_path.exists() or work_path.exists():
            raise ConversionError("conversion_destination_exists")
        work_path.mkdir()
        atomic_write_json(ensure_safe_child(work_path, "request.json"), request)
        _initialize_ledger(work_path, request)

    _prepare_target_stores(work_path, selected)
    ledger_path = ensure_safe_child(work_path, "migration-ledger.sqlite3")
    try:
        with closing(sqlite3.connect(ledger_path, timeout=30.0)) as ledger:
            ledger.execute("PRAGMA foreign_keys = ON")
            ledger.execute("PRAGMA busy_timeout = 30000")
            for plan in plans:
                _apply_table_plan(work_path, ledger, plan, request)
            ledger.commit()
        final_verified = verify_backup_stage(verified["stage"])
        if final_verified["manifest_sha256"] != verified["manifest_sha256"]:
            raise ConversionError("source_manifest_changed_during_conversion")
        _write_conversion_report(work_path, request, plans)
        verify_conversion_stage(work_path)
        result = verify_conversion_source_binding(
            source_stage=verified["stage"], output_stage=work_path
        )
        work_path.replace(final_path)
        return result
    except BaseException as error:
        _mark_failed_operations(ledger_path, _error_code(error))
        raise


def _build_plans(selections: tuple[ArchiveSelection, ...]) -> tuple[TablePlan, ...]:
    plans: list[TablePlan] = []
    for selection in selections:
        with closing(open_readonly(selection.database_path)) as connection:
            for table in selection.table_names:
                source_sha256, row_count = table_fingerprint(connection, table)
                expected = selection.expected_table_counts.get(table)
                if expected != row_count:
                    raise ConversionError("legacy_table_row_count_changed")
                if table == PROJECTED_TABLE:
                    candidate_count, projected_count = _raw_candidate_counts(
                        selection, connection, table
                    )
                    target_store = PROJECTED_STORE
                else:
                    candidate_count = 0
                    projected_count = 0
                    target_store = LEGACY_ONLY_STORE
                plans.append(
                    TablePlan(
                        selection=selection,
                        source_table=table,
                        target_store=target_store,
                        transform_version=TRANSFORM_VERSION,
                        source_sha256=source_sha256,
                        source_row_count=row_count,
                        target_candidate_count=candidate_count,
                        projected_count=projected_count,
                        unprojected_count=row_count - projected_count,
                    )
                )
    return tuple(plans)


def _raw_candidate_counts(
    selection: ArchiveSelection, connection: sqlite3.Connection, table: str
) -> tuple[int, int]:
    columns, primary_key = table_columns_and_primary_key(connection, table)
    required = {"sha256", "size_bytes", "relative_path", "created_at"}
    if not required.issubset(columns) or not primary_key:
        return 0, 0
    candidate_count = 0
    projected_count = 0
    for row in table_rows(connection, table):
        candidate, _reason, _artifact = _assess_raw_artifact(selection, row)
        if candidate:
            candidate_count += 1
        if _reason is None and candidate:
            projected_count += 1
    return candidate_count, projected_count


def _assess_raw_artifact(
    selection: ArchiveSelection, row: sqlite3.Row
) -> tuple[bool, str | None, tuple[str, int, str, str] | None]:
    try:
        digest_value = row["sha256"]
        size_value = row["size_bytes"]
        path_value = row["relative_path"]
        created_value = row["created_at"]
    except IndexError, KeyError, TypeError:
        return False, "target_fields_unavailable", None
    if (
        not isinstance(digest_value, str)
        or not isinstance(size_value, int)
        or isinstance(size_value, bool)
        or not isinstance(path_value, str)
        or not isinstance(created_value, str)
    ):
        return True, "source_artifact_metadata_invalid", None
    digest = digest_value
    size = size_value
    created_at = created_value
    try:
        relative_path = safe_relative_path(path_value)
    except BackupError:
        return True, "raw_path_untrusted", None
    if _SHA256.fullmatch(digest) is None or size < 0 or not created_at:
        return True, "source_artifact_metadata_invalid", None
    if relative_path != f"raw/{digest}.bin":
        return True, "raw_path_not_representable", None
    try:
        source_path = ensure_safe_child(selection.database_path.parent, relative_path)
    except BackupError, ConversionError:
        return True, "raw_path_untrusted", None
    if not is_regular_file(source_path):
        return True, "raw_missing", None
    actual_size, actual_digest = sha256_file(source_path)
    if actual_size != size:
        return True, "raw_size_mismatch", None
    if actual_digest != digest:
        return True, "raw_hash_mismatch", None
    return True, None, (digest, size, created_at, relative_path)


def _apply_table_plan(
    work_path: Path,
    ledger: sqlite3.Connection,
    plan: TablePlan,
    request: dict[str, Any],
) -> None:
    selected = plan.selection
    op_id = operation_id(
        backup_set_id=str(request["backup_set_id"]),
        stable_workspace_id=selected.workspace_id,
        legacy_project_uuid=selected.project_uuid,
        source_table=plan.source_table,
        target_store=plan.target_store,
        transform_version=plan.transform_version,
    )
    _upsert_operation(ledger, op_id, plan, request)
    if plan.source_row_count == 0:
        _finish_operation(ledger, op_id, plan)
        return
    with closing(open_readonly(selected.database_path)) as source_connection:
        _, primary_key = table_columns_and_primary_key(
            source_connection, plan.source_table
        )
        pending: list[tuple[Any, ...]] = []
        target_rows: list[tuple[str, int, str, str]] = []
        for row in table_rows(source_connection, plan.source_table):
            legacy_pk, source_hash, target_key, target_status, reason, artifact = (
                _row_crosswalk_state(plan, selected, row, primary_key)
            )
            if artifact is not None:
                target_rows.append(artifact)
            crosswalk = (
                selected.workspace_id,
                selected.project_uuid,
                plan.source_table,
                legacy_pk,
                op_id,
                plan.target_store,
                target_key,
                target_status,
                reason,
                source_hash,
                1,
            )
            existing = ledger.execute(
                "SELECT operation_id, target_store, target_key_json, "
                "transform_status, reason, source_hash, row_count "
                "FROM row_crosswalk WHERE workspace_id=? AND archive_uuid=? "
                "AND source_table=? AND legacy_pk_json=?",
                crosswalk[:4],
            ).fetchone()
            if existing is not None:
                expected = crosswalk[4:]
                if tuple(existing) != expected:
                    raise ConversionError("existing_crosswalk_identity_changed")
                if target_status == "projected" and artifact is not None:
                    _verify_target_artifact(work_path, selected.workspace_id, artifact)
                continue
            pending.append(crosswalk)
            if len(pending) >= _BATCH_SIZE:
                _flush_batch(work_path, ledger, selected, pending, target_rows)
                pending.clear()
                target_rows.clear()
        if pending:
            _flush_batch(work_path, ledger, selected, pending, target_rows)
    _finish_operation(ledger, op_id, plan)


def _row_crosswalk_state(
    plan: TablePlan,
    selection: ArchiveSelection,
    row: sqlite3.Row,
    primary_key: tuple[str, ...],
) -> tuple[
    str,
    str,
    str | None,
    str,
    str | None,
    tuple[str, int, str, str] | None,
]:
    legacy_pk, source_hash = row_crosswalk_material(row, primary_key)
    if plan.source_table != PROJECTED_TABLE:
        return (
            legacy_pk,
            source_hash,
            None,
            "unprojected_legacy_preserved",
            "no_explicit_target_mapping",
            None,
        )
    _candidate, reason, artifact = _assess_raw_artifact(selection, row)
    if not primary_key:
        reason = "legacy_pk_absent_rowid_locator_only"
        artifact = None
    if artifact is None:
        return (
            legacy_pk,
            source_hash,
            None,
            "unprojected_legacy_preserved",
            reason,
            None,
        )
    return (
        legacy_pk,
        source_hash,
        json.dumps(artifact[0], ensure_ascii=False),
        "projected",
        None,
        artifact,
    )


def _flush_batch(
    work_path: Path,
    ledger: sqlite3.Connection,
    selection: ArchiveSelection,
    crosswalks: list[tuple[Any, ...]],
    target_rows: list[tuple[str, int, str, str]],
) -> None:
    for digest, size, _created_at, source_relative_path in target_rows:
        _copy_verified_raw(
            selection,
            work_path,
            digest,
            size,
            str(crosswalks[0][4]),
            source_relative_path,
        )
    if target_rows:
        target_db = _ensure_target_store(work_path, selection)
        with closing(sqlite3.connect(target_db, timeout=30.0)) as target:
            target.execute("PRAGMA busy_timeout = 30000")
            target.execute("BEGIN IMMEDIATE")
            for digest, size, created_at, _source_relative_path in target_rows:
                relative_path = f"raw/{digest}.bin"
                existing = target.execute(
                    "SELECT size_bytes, relative_path, created_at "
                    "FROM raw_artifacts WHERE sha256=?",
                    (digest,),
                ).fetchone()
                expected = (size, relative_path, created_at)
                if existing is None:
                    target.execute(
                        "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
                        (digest, size, relative_path, created_at),
                    )
                elif tuple(existing) != expected:
                    target.rollback()
                    raise ConversionError("existing_target_artifact_conflict")
            target.commit()
    ledger.execute("BEGIN IMMEDIATE")
    for row in crosswalks:
        ledger.execute(
            "INSERT INTO row_crosswalk VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )
    ledger.commit()
