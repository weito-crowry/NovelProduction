"""Import preserved legacy source history into a separate B2 output copy."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

from novel_core._internal_archive_source_store_support import (
    InternalArchiveStoreError,
    LegacyFetchRecordInput,
    LegacySourceSeedInput,
)
from novel_core.internal_archive_source_store import InternalArchiveSourceStore
from novel_core.phase6_backup.models import (
    BackupError,
    atomic_write_json,
    canonical_json_bytes,
    ensure_no_links,
    ensure_safe_child,
    is_regular_file,
    load_json,
    path_is_within,
    sha256_file,
)
from novel_core.phase6_conversion.models import (
    LEGACY_ONLY_STORE,
    LEGACY_SOURCE_HISTORY_IMPORT_STATE_FILE,
    LEGACY_SOURCE_HISTORY_IMPORT_STATE_VERSION,
    PROJECTED_STORE,
    TRANSFORM_VERSION,
    ArchiveSelection,
    ConversionError,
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
    _make_request,
    _open_ledger_readonly,
    _resolve_output,
    _validate_ledger_metadata,
)

_SEED_COLUMNS = {"id", "project_id", "url", "kind", "created_at"}
_FETCH_COLUMNS = {
    "id",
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
}
_RAW_COLUMNS = {"sha256", "size_bytes", "relative_path", "created_at"}


def import_legacy_source_history_stage(
    *,
    source_stage: Path,
    conversion_stage: Path,
    output_stage_copy: Path,
    selections: dict[str, str],
    fetch_source_bindings: Mapping[str, Mapping[int, int]],
    progress_callback: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Import source_seeds and fetch_records into an independent B2 stage copy."""
    verified = verify_backup_stage(source_stage)
    selected = select_archives(verified, selections)
    unexpected_binding_assets = set(fetch_source_bindings) - {
        selection.asset_id for selection in selected
    }
    if unexpected_binding_assets:
        raise ConversionError("history_fetch_bindings_scope_mismatch")
    original = _resolve_output(conversion_stage)
    target = _resolve_output(output_stage_copy)
    if (
        target == original
        or path_is_within(target, original)
        or path_is_within(original, target)
    ):
        raise ConversionError("history_output_copy_overlaps_conversion_stage")

    request = _make_request(verified, selected)
    _validate_copy_identity(original, target, request)
    ledger_path = ensure_safe_child(original, "migration-ledger.sqlite3")
    copied_ledger_path = ensure_safe_child(target, "migration-ledger.sqlite3")
    initial_ledger_hash = sha256_file(ledger_path)[1]
    if sha256_file(copied_ledger_path)[1] != initial_ledger_hash:
        raise ConversionError("history_output_copy_ledger_mismatch")
    normalized_bindings = _normalize_fetch_source_bindings(
        selected, fetch_source_bindings
    )
    operation_sha256 = hashlib.sha256(
        canonical_json_bytes(
            {
                "request": request,
                "conversion_ledger_sha256": initial_ledger_hash,
                "source_scopes": [
                    [
                        selection.asset_id,
                        selection.workspace_id,
                        selection.project_uuid,
                        selection.database_sha256,
                    ]
                    for selection in selected
                ],
                "fetch_source_bindings": normalized_bindings,
            }
        )
    ).hexdigest()
    _set_import_state(
        target,
        operation_sha256=operation_sha256,
        backup_set_id=str(verified["manifest"]["backup_set_id"]),
        status="in_progress",
    )

    summaries: list[dict[str, Any]] = []
    with (
        closing(_open_ledger_readonly(ledger_path)) as ledger,
        closing(_open_ledger_readonly(copied_ledger_path)) as copied_ledger,
    ):
        _validate_ledger_metadata(ledger, request)
        _validate_ledger_metadata(copied_ledger, request)
        for selection in selected:
            asset_bindings = fetch_source_bindings.get(selection.asset_id, {})
            if not isinstance(asset_bindings, Mapping):
                raise ConversionError("history_fetch_bindings_invalid")
            with closing(open_readonly(selection.database_path)) as source:
                seed_rows = _read_history_table(
                    source,
                    ledger,
                    selection.workspace_id,
                    selection.project_uuid,
                    "source_seeds",
                    LEGACY_ONLY_STORE,
                    _SEED_COLUMNS,
                )
                fetch_rows = _read_history_table(
                    source,
                    ledger,
                    selection.workspace_id,
                    selection.project_uuid,
                    "fetch_records",
                    LEGACY_ONLY_STORE,
                    _FETCH_COLUMNS,
                )
                raw_rows = _read_raw_rows_for_successful_fetches(
                    source,
                    ledger,
                    selection.workspace_id,
                    selection.project_uuid,
                    fetch_rows,
                )

            workspace_root = ensure_safe_child(
                target, f"internal/workspaces/{selection.workspace_id}"
            )
            try:
                store = InternalArchiveSourceStore.open(workspace_root)
            except (InternalArchiveStoreError, OSError, sqlite3.DatabaseError) as error:
                raise ConversionError("history_target_store_invalid") from error
            _verify_copied_raw_rows(store, raw_rows)
            seeds = tuple(_seed_input(row, digest) for row, digest in seed_rows)
            fetches = tuple(_fetch_input(row, digest) for row, digest in fetch_rows)
            result = store.import_legacy_source_history(
                backup_set_id=str(verified["manifest"]["backup_set_id"]),
                archive_project_uuid=selection.project_uuid,
                source_database_sha256=selection.database_sha256,
                source_seeds=seeds,
                fetch_records=fetches,
                fetch_source_bindings=dict(asset_bindings),
            )
            summaries.append(
                {
                    "asset_id": selection.asset_id,
                    "workspace_id": selection.workspace_id,
                    "project_uuid": selection.project_uuid,
                    "seed_count": len(seeds),
                    "fetch_count": len(fetches),
                    "raw_reference_count": len(raw_rows),
                    "imported_seed_count": result.imported_seed_count,
                    "reused_seed_count": result.reused_seed_count,
                    "imported_fetch_count": result.imported_fetch_count,
                    "reused_fetch_count": result.reused_fetch_count,
                    "projected_capture_count": result.projected_capture_count,
                    "shared_capture_count": result.shared_capture_count,
                }
            )
            if progress_callback is not None:
                progress_callback(len(summaries), len(selected))
    if sha256_file(ledger_path)[1] != initial_ledger_hash:
        raise ConversionError("history_source_ledger_changed")
    if sha256_file(copied_ledger_path)[1] != initial_ledger_hash:
        raise ConversionError("history_output_ledger_changed")
    _set_import_state(
        target,
        operation_sha256=operation_sha256,
        backup_set_id=str(verified["manifest"]["backup_set_id"]),
        status="complete",
        archive_count=len(summaries),
    )
    return {
        "status": "complete",
        "backup_set_id": str(verified["manifest"]["backup_set_id"]),
        "archive_count": len(summaries),
        "archives": summaries,
    }


def _normalize_fetch_source_bindings(
    selected: tuple[ArchiveSelection, ...],
    fetch_source_bindings: Mapping[str, Mapping[int, int]],
) -> dict[str, list[list[int]]]:
    if not isinstance(fetch_source_bindings, Mapping):
        raise ConversionError("history_fetch_bindings_invalid")
    normalized: dict[str, list[list[int]]] = {}
    for selection in selected:
        asset_bindings = fetch_source_bindings.get(selection.asset_id, {})
        if not isinstance(asset_bindings, Mapping):
            raise ConversionError("history_fetch_bindings_invalid")
        pairs: list[list[int]] = []
        for fetch_id, seed_id in asset_bindings.items():
            if (
                not isinstance(fetch_id, int)
                or isinstance(fetch_id, bool)
                or fetch_id < 1
                or not isinstance(seed_id, int)
                or isinstance(seed_id, bool)
                or seed_id < 1
            ):
                raise ConversionError("history_fetch_bindings_invalid")
            pairs.append([fetch_id, seed_id])
        normalized[selection.asset_id] = sorted(pairs)
    return normalized


def _set_import_state(
    target: Path,
    *,
    operation_sha256: str,
    backup_set_id: str,
    status: str,
    archive_count: int | None = None,
) -> Path:
    state_path = ensure_safe_child(target, LEGACY_SOURCE_HISTORY_IMPORT_STATE_FILE)
    if state_path.exists():
        if not is_regular_file(state_path):
            raise ConversionError("history_import_state_invalid")
        try:
            state = load_json(state_path)
        except (BackupError, OSError, RuntimeError, ValueError, TypeError) as error:
            raise ConversionError("history_import_state_invalid") from error
        if (
            state.get("schema_version") != LEGACY_SOURCE_HISTORY_IMPORT_STATE_VERSION
            or state.get("status") not in {"in_progress", "complete"}
            or not isinstance(state.get("operation_sha256"), str)
            or state.get("backup_set_id") != backup_set_id
        ):
            raise ConversionError("history_import_state_invalid")
        if state["operation_sha256"] != operation_sha256:
            raise ConversionError("history_import_identity_conflict")

    state_document: dict[str, Any] = {
        "schema_version": LEGACY_SOURCE_HISTORY_IMPORT_STATE_VERSION,
        "status": status,
        "operation_sha256": operation_sha256,
        "backup_set_id": backup_set_id,
    }
    if archive_count is not None:
        state_document["archive_count"] = archive_count
    try:
        atomic_write_json(state_path, state_document)
    except (BackupError, OSError, RuntimeError, ValueError, TypeError) as error:
        raise ConversionError("history_import_state_write_failed") from error
    return state_path


def _validate_copy_identity(
    original: Path, target: Path, expected_request: dict[str, Any]
) -> None:
    for stage in (original, target):
        try:
            ensure_no_links(stage)
            request = load_json(ensure_safe_child(stage, "request.json"))
            report = load_json(ensure_safe_child(stage, "conversion-report.json"))
        except (BackupError, OSError, RuntimeError, ValueError, TypeError) as error:
            raise ConversionError("history_conversion_stage_invalid") from error
        if request != expected_request or report.get("status") != "complete":
            raise ConversionError("history_conversion_stage_identity_mismatch")


def _read_history_table(
    source: sqlite3.Connection,
    ledger: sqlite3.Connection,
    workspace_id: str,
    project_uuid: str,
    table: str,
    target_store: str,
    expected_columns: set[str],
) -> tuple[tuple[sqlite3.Row, str], ...]:
    columns, primary_key = table_columns_and_primary_key(source, table)
    if set(columns) != expected_columns or primary_key != ("id",):
        raise ConversionError("legacy_history_table_schema_mismatch")
    fingerprint, row_count = table_fingerprint(source, table)
    _verify_operation(
        ledger,
        workspace_id=workspace_id,
        project_uuid=project_uuid,
        table=table,
        target_store=target_store,
        expected_hash=fingerprint,
        expected_count=row_count,
    )
    rows: list[tuple[sqlite3.Row, str]] = []
    for row in table_rows(source, table):
        legacy_pk, row_hash = row_crosswalk_material(row, primary_key)
        _verify_crosswalk(
            ledger,
            workspace_id=workspace_id,
            project_uuid=project_uuid,
            table=table,
            legacy_pk=legacy_pk,
            expected_hash=row_hash,
            target_store=target_store,
            expected_status="unprojected_legacy_preserved",
            expected_target=None,
        )
        rows.append((row, row_hash))
    _verify_crosswalk_count(
        ledger,
        workspace_id=workspace_id,
        project_uuid=project_uuid,
        table=table,
        expected_count=row_count,
    )
    return tuple(rows)


def _read_raw_rows_for_successful_fetches(
    source: sqlite3.Connection,
    ledger: sqlite3.Connection,
    workspace_id: str,
    project_uuid: str,
    fetch_rows: tuple[tuple[sqlite3.Row, str], ...],
) -> tuple[sqlite3.Row, ...]:
    needed = {
        str(row["artifact_sha256"])
        for row, _row_hash in fetch_rows
        if row["status"] == "succeeded" and row["artifact_sha256"] is not None
    }
    columns, primary_key = table_columns_and_primary_key(source, "raw_artifacts")
    if set(columns) != _RAW_COLUMNS or primary_key != ("sha256",):
        raise ConversionError("legacy_raw_table_schema_mismatch")
    fingerprint, row_count = table_fingerprint(source, "raw_artifacts")
    _verify_operation(
        ledger,
        workspace_id=workspace_id,
        project_uuid=project_uuid,
        table="raw_artifacts",
        target_store=PROJECTED_STORE,
        expected_hash=fingerprint,
        expected_count=row_count,
    )
    found: dict[str, sqlite3.Row] = {}
    for digest in sorted(needed):
        row = source.execute(
            "SELECT * FROM raw_artifacts WHERE sha256 = ?", (digest,)
        ).fetchone()
        if row is None:
            raise ConversionError("legacy_fetch_raw_row_missing")
        legacy_pk, row_hash = row_crosswalk_material(row, primary_key)
        _verify_crosswalk(
            ledger,
            workspace_id=workspace_id,
            project_uuid=project_uuid,
            table="raw_artifacts",
            legacy_pk=legacy_pk,
            expected_hash=row_hash,
            target_store=PROJECTED_STORE,
            expected_status="projected",
            expected_target=digest,
        )
        found[digest] = row
    return tuple(found[digest] for digest in sorted(found))


def _verify_operation(
    ledger: sqlite3.Connection,
    *,
    workspace_id: str,
    project_uuid: str,
    table: str,
    target_store: str,
    expected_hash: str,
    expected_count: int,
) -> None:
    rows = ledger.execute(
        """SELECT source_sha256, source_row_count, target_store,
                  transform_version, status
           FROM operations
           WHERE backup_set_id = (
                   SELECT backup_set_id FROM ledger_metadata WHERE singleton = 1
                 )
             AND workspace_id = ? AND archive_project_uuid = ?
             AND source_table = ?""",
        (workspace_id, project_uuid, table),
    ).fetchall()
    expected = (
        expected_hash,
        expected_count,
        target_store,
        TRANSFORM_VERSION,
        "complete",
    )
    if len(rows) != 1 or tuple(rows[0]) != expected:
        raise ConversionError("history_ledger_operation_mismatch")


def _verify_crosswalk(
    ledger: sqlite3.Connection,
    *,
    workspace_id: str,
    project_uuid: str,
    table: str,
    legacy_pk: str,
    expected_hash: str,
    target_store: str,
    expected_status: str,
    expected_target: str | None,
) -> None:
    row = ledger.execute(
        """SELECT target_store, target_key_json, transform_status, source_hash,
                  row_count
           FROM row_crosswalk
           WHERE workspace_id = ? AND archive_uuid = ? AND source_table = ?
             AND legacy_pk_json = ?""",
        (workspace_id, project_uuid, table, legacy_pk),
    ).fetchone()
    actual_target: str | None = None
    expected_key_json = (
        None
        if expected_target is None
        else json.dumps(expected_target, ensure_ascii=False)
    )
    if row is not None and row[1] is not None:
        try:
            decoded = json.loads(str(row[1]))
        except json.JSONDecodeError as error:
            raise ConversionError("history_ledger_target_key_invalid") from error
        if not isinstance(decoded, str):
            raise ConversionError("history_ledger_target_key_invalid")
        actual_target = decoded
    if (
        row is None
        or tuple(row)
        != (target_store, expected_key_json, expected_status, expected_hash, 1)
        or actual_target != expected_target
    ):
        raise ConversionError("history_ledger_row_mismatch")


def _verify_crosswalk_count(
    ledger: sqlite3.Connection,
    *,
    workspace_id: str,
    project_uuid: str,
    table: str,
    expected_count: int,
) -> None:
    count = ledger.execute(
        """SELECT COUNT(*) FROM row_crosswalk
           WHERE workspace_id = ? AND archive_uuid = ? AND source_table = ?""",
        (workspace_id, project_uuid, table),
    ).fetchone()
    if count is None or int(count[0]) != expected_count:
        raise ConversionError("history_ledger_row_count_mismatch")


def _seed_input(row: sqlite3.Row, row_hash: str) -> LegacySourceSeedInput:
    fields = ("id", "project_id", "url", "kind", "created_at")
    values = tuple(row[name] for name in fields)
    if (
        not isinstance(values[0], int)
        or isinstance(values[0], bool)
        or not all(isinstance(value, str) for value in values[1:])
    ):
        raise ConversionError("legacy_seed_field_type_mismatch")
    return LegacySourceSeedInput(
        id=int(row["id"]),
        project_id=str(row["project_id"]),
        url=str(row["url"]),
        kind=str(row["kind"]),
        created_at=str(row["created_at"]),
        source_row_sha256=row_hash,
    )


def _fetch_input(row: sqlite3.Row, row_hash: str) -> LegacyFetchRecordInput:
    if not isinstance(row["id"], int) or isinstance(row["id"], bool):
        raise ConversionError("legacy_fetch_field_type_mismatch")
    if not isinstance(row["project_id"], str) or not isinstance(
        row["source_kind"], str
    ):
        raise ConversionError("legacy_fetch_field_type_mismatch")
    nullable_text_fields = (
        "requested_url",
        "final_url",
        "import_name",
        "content_type",
        "charset_hint",
        "error_kind",
        "error_message",
    )
    for name in nullable_text_fields:
        if row[name] is not None and not isinstance(row[name], str):
            raise ConversionError("legacy_fetch_field_type_mismatch")
    for name in ("started_at", "finished_at", "status"):
        if not isinstance(row[name], str):
            raise ConversionError("legacy_fetch_field_type_mismatch")
    if row["http_status"] is not None and (
        not isinstance(row["http_status"], int) or isinstance(row["http_status"], bool)
    ):
        raise ConversionError("legacy_fetch_field_type_mismatch")
    if row["artifact_sha256"] is not None and not isinstance(
        row["artifact_sha256"], str
    ):
        raise ConversionError("legacy_fetch_field_type_mismatch")
    return LegacyFetchRecordInput(
        id=row["id"],
        project_id=row["project_id"],
        source_kind=row["source_kind"],
        requested_url=row["requested_url"],
        final_url=row["final_url"],
        import_name=row["import_name"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        http_status=row["http_status"],
        content_type=row["content_type"],
        charset_hint=row["charset_hint"],
        artifact_sha256=row["artifact_sha256"],
        status=row["status"],
        error_kind=row["error_kind"],
        error_message=row["error_message"],
        source_row_sha256=row_hash,
    )


def _verify_copied_raw_rows(
    store: InternalArchiveSourceStore, rows: tuple[sqlite3.Row, ...]
) -> None:
    with closing(_open_readonly_store_database(store.database_path)) as target:
        for row in rows:
            digest = str(row["sha256"])
            stored = target.execute(
                """SELECT size_bytes, relative_path, created_at
                   FROM raw_artifacts WHERE sha256 = ?""",
                (digest,),
            ).fetchone()
            expected = (
                int(row["size_bytes"]),
                f"raw/{digest}.bin",
                str(row["created_at"]),
            )
            if stored is None or tuple(stored) != expected:
                raise ConversionError("history_copied_raw_metadata_mismatch")
            try:
                content = store.read_raw(digest)
            except (InternalArchiveStoreError, OSError) as error:
                raise ConversionError("history_copied_raw_integrity_failed") from error
            if len(content) != expected[0]:
                raise ConversionError("history_copied_raw_integrity_failed")


def _open_readonly_store_database(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection
