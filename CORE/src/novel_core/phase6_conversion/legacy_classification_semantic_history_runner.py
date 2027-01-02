"""Operator runner for importing legacy classification and semantic history."""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import threading
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO
from uuid import UUID

from novel_core.phase6_backup.models import (
    BackupError,
    ensure_no_links,
    ensure_safe_child,
    is_regular_file,
    load_json,
    path_is_within,
    sha256_file,
)
from novel_core.phase6_conversion.legacy_classification_semantic_history import (
    import_legacy_classification_semantic_history_stage,
)
from novel_core.phase6_conversion.legacy_classification_semantic_history_schema import (
    LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_DATABASE,
    LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_SCHEMA_VERSION,
    LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_STATE_FILE,
)
from novel_core.phase6_conversion.legacy_parse_history_models import (
    LegacyParseHistoryProgress,
)
from novel_core.phase6_conversion.legacy_source_history_progress import (
    _open_jsonl_append,
)
from novel_core.phase6_conversion.models import ConversionError
from novel_core.phase6_conversion.source import open_readonly

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class LegacyClassificationSemanticHistoryRunError(RuntimeError):
    """Stable, safe-to-report runner error."""

    def __init__(self, code: str, *, phase: str, exit_code: int) -> None:
        super().__init__(code)
        self.code = code
        self.phase = phase
        self.exit_code = exit_code


def default_log_path(copy_path: Path) -> Path:
    return copy_path.with_name(
        f"{copy_path.name}.legacy-classification-semantic-history.jsonl"
    )


def run_legacy_classification_semantic_history_import(
    *,
    source_stage: Path,
    conversion_stage: Path,
    copy_path: Path,
    log_path: Path | None = None,
    heartbeat_seconds: int = 30,
) -> dict[str, Any]:
    """Import B3 history into the supplied existing B1 copy, without recopying."""
    started = time.monotonic()
    if heartbeat_seconds < 1 or heartbeat_seconds > 86400:
        raise LegacyClassificationSemanticHistoryRunError(
            "arguments_invalid", phase="preflight", exit_code=2
        )

    source, conversion, output = _resolve_roots(
        source_stage, conversion_stage, copy_path
    )
    _request, selections, workspace_ordinals = _load_request(source, conversion)
    chosen_log = _log_destination(
        log_path or default_log_path(output), source, conversion, output
    )
    reporter = LegacyClassificationSemanticHistoryReporter(
        chosen_log,
        started=started,
        heartbeat_seconds=heartbeat_seconds,
        workspace_ordinals=workspace_ordinals,
    )
    try:
        reporter.start()
    except OSError as error:
        raise LegacyClassificationSemanticHistoryRunError(
            "log_unavailable", phase="preflight", exit_code=2
        ) from error

    try:
        reporter.set_phase(
            "classification_semantic_history_import",
            activity="b2_ledger_plan_and_workspace_validation",
        )
        imported = import_legacy_classification_semantic_history_stage(
            source_stage=source,
            conversion_stage=conversion,
            output_stage_copy=output,
            selections=selections,
            progress_callback=reporter.progress,
        )
        result = {
            "status": "complete",
            "archive_count": len(selections),
            "workspace_count": int(imported["workspace_count"]),
            "table_count": int(imported["table_count"]),
            "row_count": int(imported["row_count"]),
            "primary_table_count": int(imported["primary_table_count"]),
            "primary_row_count": int(imported["primary_row_count"]),
            "dependency_table_count": int(imported["dependency_table_count"]),
            "dependency_row_count": int(imported["dependency_row_count"]),
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "full_parity": False,
            "log_file": str(chosen_log),
        }
        reporter.finish("run_complete", **result)
        return result
    except ConversionError as error:
        reporter.finish("run_failed", reason=error.code)
        raise LegacyClassificationSemanticHistoryRunError(
            error.code, phase="import", exit_code=4
        ) from error
    except (BackupError, OSError, RuntimeError, TypeError, ValueError) as error:
        reporter.finish(
            "run_failed", reason="operation_failed", exception_type=type(error).__name__
        )
        raise LegacyClassificationSemanticHistoryRunError(
            "operation_failed", phase="import", exit_code=4
        ) from error
    except Exception as error:
        reporter.finish(
            "run_failed", reason="unexpected_error", exception_type=type(error).__name__
        )
        raise LegacyClassificationSemanticHistoryRunError(
            "unexpected_error", phase="import", exit_code=5
        ) from error
    finally:
        reporter.close()


def verify_legacy_classification_semantic_history_completion(
    *,
    source_stage: Path,
    conversion_stage: Path,
    copy_path: Path,
    log_path: Path | None = None,
    heartbeat_seconds: int = 30,
) -> dict[str, Any]:
    """Check B3 completion markers and workspace metadata without scanning rows."""
    started = time.monotonic()
    if heartbeat_seconds < 1 or heartbeat_seconds > 86400:
        raise LegacyClassificationSemanticHistoryRunError(
            "arguments_invalid", phase="preflight", exit_code=2
        )
    source, conversion, output = _resolve_roots(
        source_stage, conversion_stage, copy_path
    )
    request, _selections, workspace_ordinals = _load_request(source, conversion)
    chosen_log = _log_destination(
        log_path or default_log_path(output), source, conversion, output
    )
    reporter = LegacyClassificationSemanticHistoryReporter(
        chosen_log,
        started=started,
        heartbeat_seconds=heartbeat_seconds,
        workspace_ordinals=workspace_ordinals,
    )
    try:
        reporter.start()
    except OSError as error:
        raise LegacyClassificationSemanticHistoryRunError(
            "log_unavailable", phase="preflight", exit_code=2
        ) from error

    try:
        reporter.set_phase(
            "completion_marker_check",
            activity="completion_marker_and_workspace_metadata_read",
        )
        result = _verify_completion_markers(output, request)
        result["elapsed_seconds"] = round(time.monotonic() - started, 3)
        result["full_parity"] = False
        result["log_file"] = str(chosen_log)
        reporter.finish("verify_complete", **result)
        return result
    except (
        ConversionError,
        BackupError,
        OSError,
        RuntimeError,
        sqlite3.DatabaseError,
        TypeError,
        ValueError,
    ) as error:
        reason = error.code if isinstance(error, ConversionError) else "marker_invalid"
        reporter.finish("verify_failed", reason=reason)
        raise LegacyClassificationSemanticHistoryRunError(
            reason, phase="verify", exit_code=4
        ) from error
    finally:
        reporter.close()


def _resolve_roots(
    source_stage: Path, conversion_stage: Path, copy_path: Path
) -> tuple[Path, Path, Path]:
    try:
        source = _existing_directory(source_stage)
        conversion = _existing_directory(conversion_stage)
        output = _existing_directory(copy_path)
    except (BackupError, OSError, RuntimeError, ValueError) as error:
        raise LegacyClassificationSemanticHistoryRunError(
            "stage_unavailable", phase="preflight", exit_code=2
        ) from error
    if (
        path_is_within(source, conversion)
        or path_is_within(conversion, source)
        or path_is_within(output, source)
        or path_is_within(source, output)
        or path_is_within(output, conversion)
        or path_is_within(conversion, output)
    ):
        raise LegacyClassificationSemanticHistoryRunError(
            "stage_paths_overlap", phase="preflight", exit_code=2
        )
    return source, conversion, output


def _existing_directory(path: Path) -> Path:
    raw = Path(path).expanduser()
    ensure_no_links(raw)
    resolved = raw.resolve(strict=True)
    if not resolved.is_dir():
        raise OSError("stage path is not a directory")
    return resolved


def _load_request(
    source: Path, conversion: Path
) -> tuple[dict[str, Any], dict[str, str], dict[str, int]]:
    try:
        manifest_path = ensure_safe_child(source, "backup-manifest.json")
        request_path = ensure_safe_child(conversion, "request.json")
        if not is_regular_file(manifest_path) or not is_regular_file(request_path):
            raise LegacyClassificationSemanticHistoryRunError(
                "request_unavailable", phase="preflight", exit_code=2
            )
        manifest = load_json(manifest_path)
        request = load_json(request_path)
        if not isinstance(manifest, dict) or not isinstance(request, dict):
            raise LegacyClassificationSemanticHistoryRunError(
                "request_invalid", phase="preflight", exit_code=2
            )
        if (
            manifest.get("manifest_version") != 1
            or manifest.get("status") != "complete"
            or manifest.get("valid") is not True
            or not isinstance(manifest.get("backup_set_id"), str)
            or request.get("backup_set_id") != manifest.get("backup_set_id")
            or request.get("source_manifest_sha256") != sha256_file(manifest_path)[1]
        ):
            raise LegacyClassificationSemanticHistoryRunError(
                "source_request_mismatch", phase="preflight", exit_code=2
            )
        raw_selections = request.get("archive_selections")
        if not isinstance(raw_selections, list) or not raw_selections:
            raise LegacyClassificationSemanticHistoryRunError(
                "archive_selection_invalid", phase="preflight", exit_code=2
            )
        selections: dict[str, str] = {}
        for item in raw_selections:
            if not isinstance(item, dict):
                raise LegacyClassificationSemanticHistoryRunError(
                    "archive_selection_invalid", phase="preflight", exit_code=2
                )
            asset_id = item.get("asset_id")
            workspace_id = item.get("workspace_id")
            if not isinstance(asset_id, str) or not isinstance(workspace_id, str):
                raise LegacyClassificationSemanticHistoryRunError(
                    "archive_selection_invalid", phase="preflight", exit_code=2
                )
            try:
                UUID(workspace_id)
            except ValueError as error:
                raise LegacyClassificationSemanticHistoryRunError(
                    "archive_selection_invalid", phase="preflight", exit_code=2
                ) from error
            if asset_id in selections or workspace_id in selections.values():
                raise LegacyClassificationSemanticHistoryRunError(
                    "archive_selection_invalid", phase="preflight", exit_code=2
                )
            selections[asset_id] = workspace_id
        ordinals = {
            workspace_id: index
            for index, (_asset_id, workspace_id) in enumerate(
                sorted(selections.items()), start=1
            )
        }
        return request, selections, ordinals
    except LegacyClassificationSemanticHistoryRunError:
        raise
    except (BackupError, OSError, RuntimeError, TypeError, ValueError) as error:
        raise LegacyClassificationSemanticHistoryRunError(
            "request_invalid", phase="preflight", exit_code=2
        ) from error


def _log_destination(path: Path, source: Path, conversion: Path, output: Path) -> Path:
    try:
        ensure_no_links(path, include_leaf=False)
        resolved = Path(path).expanduser().parent.resolve(strict=True) / Path(path).name
    except (BackupError, OSError, RuntimeError, ValueError) as error:
        raise LegacyClassificationSemanticHistoryRunError(
            "log_unavailable", phase="preflight", exit_code=2
        ) from error
    if not resolved.name or not resolved.parent.is_dir() or resolved.is_dir():
        raise LegacyClassificationSemanticHistoryRunError(
            "log_unavailable", phase="preflight", exit_code=2
        )
    if any(
        path_is_within(resolved, protected) or path_is_within(protected, resolved)
        for protected in (source, conversion, output)
    ):
        raise LegacyClassificationSemanticHistoryRunError(
            "log_path_overlaps_stage", phase="preflight", exit_code=2
        )
    return resolved


def _verify_completion_markers(
    output: Path, request: Mapping[str, Any]
) -> dict[str, Any]:
    backup_set_id = request.get("backup_set_id")
    selections = request.get("archive_selections")
    if not isinstance(backup_set_id, str) or not isinstance(selections, list):
        raise ConversionError("legacy_classification_semantic_state_invalid")
    archive_count = len(selections)
    state_path = ensure_safe_child(
        output, LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_STATE_FILE
    )
    if not is_regular_file(state_path):
        raise ConversionError("legacy_classification_semantic_state_missing")
    state = load_json(state_path)
    if (
        not isinstance(state, dict)
        or state.get("schema_version")
        != LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_SCHEMA_VERSION
        or state.get("status") != "complete"
        or state.get("backup_set_id") != backup_set_id
        or not isinstance(state.get("operation_sha256"), str)
        or _SHA256.fullmatch(str(state.get("operation_sha256"))) is None
        or state.get("archive_count") != archive_count
    ):
        raise ConversionError("legacy_classification_semantic_import_incomplete")

    stage_counts = {
        name: _marker_count(state.get(name))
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
        "table_count": 0,
        "row_count": 0,
        "primary_table_count": 0,
        "primary_row_count": 0,
        "dependency_table_count": 0,
        "dependency_row_count": 0,
    }
    for item in selections:
        if not isinstance(item, dict) or not isinstance(item.get("workspace_id"), str):
            raise ConversionError("legacy_classification_semantic_state_invalid")
        workspace_id = str(item["workspace_id"])
        try:
            UUID(workspace_id)
            store_path = ensure_safe_child(
                output,
                "internal/workspaces/"
                f"{workspace_id}/{LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_DATABASE}",
            )
        except (BackupError, ValueError) as error:
            raise ConversionError(
                "legacy_classification_semantic_store_path_unsafe"
            ) from error
        if not is_regular_file(store_path):
            raise ConversionError("legacy_classification_semantic_store_incomplete")
        try:
            connection = open_readonly(store_path)
            try:
                version = connection.execute("PRAGMA user_version").fetchone()
                marker = connection.execute(
                    "SELECT schema_version, workspace_id, backup_set_id, "
                    "operation_sha256, status, table_count, row_count, "
                    "primary_table_count, primary_row_count, completed_at "
                    "FROM legacy_classification_semantic_history_imports "
                    "WHERE singleton=1"
                ).fetchone()
            finally:
                connection.close()
        except sqlite3.DatabaseError as error:
            raise ConversionError(
                "legacy_classification_semantic_store_incomplete"
            ) from error
        if (
            version is None
            or int(version[0]) != LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_SCHEMA_VERSION
            or marker is None
            or int(marker[0]) != LEGACY_CLASSIFICATION_SEMANTIC_HISTORY_SCHEMA_VERSION
            or str(marker[1]) != workspace_id
            or str(marker[2]) != backup_set_id
            or not isinstance(marker[3], str)
            or _SHA256.fullmatch(str(marker[3])) is None
            or str(marker[4]) != "complete"
            or marker[9] is None
        ):
            raise ConversionError("legacy_classification_semantic_store_incomplete")
        table_count = _marker_count(marker[5])
        row_count = _marker_count(marker[6])
        primary_table_count = _marker_count(marker[7])
        primary_row_count = _marker_count(marker[8])
        if primary_table_count > table_count or primary_row_count > row_count:
            raise ConversionError("legacy_classification_semantic_store_incomplete")
        totals["table_count"] += table_count
        totals["row_count"] += row_count
        totals["primary_table_count"] += primary_table_count
        totals["primary_row_count"] += primary_row_count
        totals["dependency_table_count"] += table_count - primary_table_count
        totals["dependency_row_count"] += row_count - primary_row_count

    if any(totals[name] != stage_counts[name] for name in totals):
        raise ConversionError(
            "legacy_classification_semantic_completion_counts_mismatch"
        )
    return {
        "status": "complete",
        "archive_count": archive_count,
        "workspace_count": archive_count,
        **stage_counts,
        "validation_scope": "completion_markers_only",
    }


def _marker_count(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ConversionError("legacy_classification_semantic_state_invalid")
    return value


class LegacyClassificationSemanticHistoryReporter:
    def __init__(
        self,
        log_path: Path,
        *,
        started: float,
        heartbeat_seconds: int,
        workspace_ordinals: Mapping[str, int],
    ) -> None:
        self.log_path = log_path
        self.started = started
        self.heartbeat_seconds = heartbeat_seconds
        self.workspace_ordinals = workspace_ordinals
        self.run_id = uuid.uuid4().hex
        self.phase = "preflight"
        self.workspace_ordinal: int | None = None
        self.workspaces_completed = 0
        self.workspaces_total = len(workspace_ordinals)
        self.table: str | None = None
        self.rows_completed = 0
        self.rows_total = 0
        self.activity = "request_and_marker_validation"
        self.stream: TextIO | None = None
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._heartbeat, daemon=True)

    def start(self) -> None:
        self.stream = _open_jsonl_append(self.log_path)
        self._write("run_started")
        self.thread.start()

    def set_phase(self, phase: str, *, activity: str) -> None:
        with self.lock:
            self.phase = phase
            self.activity = activity
        self._write("phase_changed")

    def progress(self, item: LegacyParseHistoryProgress) -> None:
        ordinal = self.workspace_ordinals.get(item.workspace_id)
        activity = "b2_canonical_pk_hash_row_lookup"
        with self.lock:
            self.phase = item.phase
            self.workspace_ordinal = ordinal
            self.workspaces_completed = item.workspaces_completed
            self.workspaces_total = item.workspaces_total
            self.table = item.source_table
            self.rows_completed = item.rows_completed
            self.rows_total = item.rows_total
            self.activity = activity
        self._write(
            "progress",
            progress_phase=item.phase,
            workspace_ordinal=ordinal,
            workspaces_completed=item.workspaces_completed,
            workspaces_total=item.workspaces_total,
            table=item.source_table,
            rows_completed=item.rows_completed,
            rows_total=item.rows_total,
            activity=activity,
        )
        print(
            f"Phase7-B3 {item.phase} workspace={ordinal or 0}/"
            f"{item.workspaces_total} table={item.source_table or '-'} "
            f"rows={item.rows_completed}/{item.rows_total} activity={activity}",
            file=sys.stderr,
            flush=True,
        )

    def finish(self, event: str, **details: Any) -> None:
        self._write(event, **details)

    def close(self) -> None:
        self.stop_event.set()
        if self.thread.is_alive():
            self.thread.join(timeout=self.heartbeat_seconds + 1)
        if self.stream is not None:
            self.stream.close()

    def _heartbeat(self) -> None:
        while not self.stop_event.wait(self.heartbeat_seconds):
            self._write("heartbeat")
            with self.lock:
                phase = self.phase
                workspace = self.workspace_ordinal
                completed = self.workspaces_completed
                total = self.workspaces_total
                table = self.table
                rows = self.rows_completed
                row_total = self.rows_total
                activity = self.activity
            print(
                f"Phase7-B3 heartbeat phase={phase} "
                f"workspace={workspace or 0}/{total} table={table or '-'} "
                f"rows={rows}/{row_total} workspaces_completed={completed}/{total} "
                f"activity={activity} "
                f"elapsed_seconds={int(time.monotonic() - self.started)}",
                file=sys.stderr,
                flush=True,
            )

    def _write(self, event: str, **details: Any) -> None:
        with self.lock:
            if self.stream is None:
                raise RuntimeError("log stream is not open")
            record = {
                "event": event,
                "run_id": self.run_id,
                "phase": self.phase,
                "elapsed_seconds": round(time.monotonic() - self.started, 3),
                "workspace_ordinal": self.workspace_ordinal,
                "workspaces_completed": self.workspaces_completed,
                "workspaces_total": self.workspaces_total,
                "table": self.table,
                "rows_completed": self.rows_completed,
                "rows_total": self.rows_total,
                "activity": self.activity,
                **{key: value for key, value in details.items() if value is not None},
            }
            self.stream.write(
                json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
            )
            self.stream.flush()
