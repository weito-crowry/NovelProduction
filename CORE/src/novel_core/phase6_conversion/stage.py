"""Isolated output-stage creation, safety, and verification helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from novel_core._internal_archive_source_store_support import DEFAULT_MAX_BYTES
from novel_core.internal_archive_source_store import InternalArchiveSourceStore
from novel_core.phase6_backup.models import (
    BackupError,
    ensure_no_links,
    ensure_safe_child,
    is_regular_file,
    load_json,
    path_is_within,
    sha256_file,
)
from novel_core.phase6_conversion.models import (
    LEDGER_SCHEMA_VERSION,
    LEGACY_SOURCE_HISTORY_IMPORT_STATE_FILE,
    LEGACY_SOURCE_HISTORY_IMPORT_STATE_VERSION,
    PROJECTED_STORE,
    TRANSFORM_VERSION,
    ArchiveSelection,
    ConversionError,
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$", re.ASCII)


def _initialize_ledger(work_path: Path, request: dict[str, Any]) -> None:
    path = ensure_safe_child(work_path, "migration-ledger.sqlite3")
    if path.exists():
        raise ConversionError("conversion_ledger_already_exists")
    sql_path = Path(__file__).parent / "migrations" / "001_crosswalk_ledger.sql"
    try:
        schema = sql_path.read_text(encoding="utf-8")
    except OSError as error:
        raise ConversionError("conversion_ledger_schema_missing") from error
    with closing(sqlite3.connect(path)) as ledger:
        ledger.executescript(schema)
        ledger.execute(
            "INSERT INTO ledger_metadata VALUES (1, ?, ?, ?, ?, ?)",
            (
                LEDGER_SCHEMA_VERSION,
                request["backup_set_id"],
                request["source_manifest_sha256"],
                TRANSFORM_VERSION,
                _utc_now(),
            ),
        )
        ledger.commit()


def _prepare_target_stores(
    work_path: Path, selections: tuple[ArchiveSelection, ...]
) -> None:
    for selection in selections:
        root = _target_workspace(work_path, selection.workspace_id)
        database = root / "source-store.sqlite3"
        if database.exists():
            store = InternalArchiveSourceStore.open_readonly(
                root, max_bytes=DEFAULT_MAX_BYTES
            )
            if store.workspace_id != selection.workspace_id:
                raise ConversionError("existing_target_workspace_id_conflict")
        elif root.exists() and any(root.iterdir()):
            raise ConversionError("existing_target_workspace_conflict")
        else:
            root.mkdir(parents=True, exist_ok=True)
            InternalArchiveSourceStore.initialize(
                root,
                workspace_id=selection.workspace_id,
                max_bytes=DEFAULT_MAX_BYTES,
            )


def _ensure_target_store(work_path: Path, selection: ArchiveSelection) -> Path:
    _prepare_target_stores(work_path, (selection,))
    return _target_workspace(work_path, selection.workspace_id) / "source-store.sqlite3"


def _target_workspace(work_path: Path, workspace_id: str) -> Path:
    return ensure_safe_child(
        work_path,
        f"internal/workspaces/{workspace_id}",
    )


def _copy_verified_raw(
    selection: ArchiveSelection,
    work_path: Path,
    digest: str,
    size: int,
    operation: str,
    source_relative_path: str,
) -> None:
    source = ensure_safe_child(selection.database_path.parent, source_relative_path)
    actual_size, actual_digest = sha256_file(source)
    if actual_size != size or actual_digest != digest:
        raise ConversionError("source_raw_changed_during_conversion")
    target_root = _target_workspace(work_path, selection.workspace_id)
    target_raw = ensure_safe_child(target_root, f"raw/{digest}.bin")
    target_raw.parent.mkdir(parents=True, exist_ok=True)
    if target_raw.exists():
        if not is_regular_file(target_raw):
            raise ConversionError("existing_target_raw_not_regular")
        found_size, found_digest = sha256_file(target_raw)
        if found_size != size or found_digest != digest:
            raise ConversionError("existing_target_raw_conflict")
        return
    temporary = ensure_safe_child(target_raw.parent, ".copy.tmp")
    if temporary.exists():
        if temporary.is_symlink() or not is_regular_file(temporary):
            raise ConversionError("target_raw_temporary_unsafe")
        temp_size, temp_digest = sha256_file(temporary)
        if temp_size != size or temp_digest != digest:
            temporary.unlink()
    if not temporary.exists():
        with source.open("rb", buffering=0) as input_stream:
            with temporary.open("xb", buffering=0) as output_stream:
                while chunk := input_stream.read(1024 * 1024):
                    output_stream.write(chunk)
                output_stream.flush()
                os.fsync(output_stream.fileno())
        temp_size, temp_digest = sha256_file(temporary)
        if temp_size != size or temp_digest != digest:
            raise ConversionError("target_raw_copy_verification_failed")
    try:
        os.link(temporary, target_raw)
    except FileExistsError as error:
        found_size, found_digest = sha256_file(target_raw)
        if found_size != size or found_digest != digest:
            raise ConversionError("existing_target_raw_conflict") from error
    except OSError as error:
        raise ConversionError("target_raw_atomic_publish_failed") from error
    temporary.unlink(missing_ok=True)


def _verify_target_artifact(
    work_path: Path, workspace_id: str, artifact: tuple[str, int, str, str]
) -> None:
    digest, size, created_at, _source_relative_path = artifact
    target_root = _target_workspace(work_path, workspace_id)
    store = InternalArchiveSourceStore.open_readonly(
        target_root, max_bytes=DEFAULT_MAX_BYTES
    )
    if store.workspace_id != workspace_id:
        raise ConversionError("existing_target_workspace_id_conflict")
    raw = store.read_raw(digest)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
        raise ConversionError("target_raw_verification_failed")
    with closing(
        sqlite3.connect(f"{store.database_path.as_uri()}?mode=ro", uri=True)
    ) as db:
        row = db.execute(
            "SELECT size_bytes, relative_path, created_at "
            "FROM raw_artifacts WHERE sha256=?",
            (digest,),
        ).fetchone()
    if row is None or tuple(row) != (size, f"raw/{digest}.bin", created_at):
        raise ConversionError("target_artifact_metadata_mismatch")


def _validate_output_path(
    source_stage: Path, output_stage: Path, *, allow_existing: bool = False
) -> Path:
    raw = Path(output_stage).expanduser()
    try:
        if not raw.parent.exists() or not raw.parent.is_dir():
            raise ConversionError("conversion_output_parent_missing")
        ensure_no_links(raw)
        target = raw.resolve(strict=False)
        source = source_stage.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ConversionError("conversion_output_path_invalid") from error
    if not target.name or (target.exists() and not allow_existing):
        if target.exists() and not allow_existing:
            raise ConversionError("conversion_destination_exists")
        raise ConversionError("conversion_output_path_invalid")
    if path_is_within(target, source) or path_is_within(source, target):
        raise ConversionError("conversion_stage_overlap")
    for parent in (target, *target.parents):
        if (parent / ".git").exists():
            raise ConversionError("conversion_destination_inside_repository")
    return target


def _make_request(
    verified: dict[str, Any], selected: tuple[ArchiveSelection, ...]
) -> dict[str, Any]:
    return {
        "request_version": 1,
        "backup_set_id": verified["manifest"]["backup_set_id"],
        "source_manifest_sha256": verified["manifest_sha256"],
        "transform_version": TRANSFORM_VERSION,
        "archive_selections": [
            {
                "asset_id": selection.asset_id,
                "workspace_id": selection.workspace_id,
                "database_sha256": selection.database_sha256,
            }
            for selection in selected
        ],
    }


def _assert_request_matches(stage: Path, expected: dict[str, Any]) -> None:
    request = load_json(ensure_safe_child(stage, "request.json"))
    if request != expected:
        raise ConversionError("resume_identity_or_input_changed")


def _validate_work_tree(stage: Path) -> None:
    ensure_no_links(stage)
    if not stage.is_dir():
        raise ConversionError("resume_stage_not_directory")


def _resolve_output(path: Path) -> Path:
    try:
        raw_path = Path(path).expanduser()
        ensure_no_links(raw_path)
        resolved = raw_path.resolve(strict=True)
        if not resolved.is_dir():
            raise ConversionError("conversion_stage_not_directory")
        return resolved
    except ConversionError:
        raise
    except (BackupError, OSError, RuntimeError) as error:
        raise ConversionError("conversion_stage_not_found") from error


def _open_ledger_readonly(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=10.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _validate_ledger_metadata(
    ledger: sqlite3.Connection, request: dict[str, Any]
) -> None:
    version = ledger.execute("PRAGMA user_version").fetchone()
    metadata = ledger.execute(
        "SELECT schema_version, backup_set_id, source_manifest_sha256, "
        "transform_version "
        "FROM ledger_metadata WHERE singleton=1"
    ).fetchone()
    expected = (
        LEDGER_SCHEMA_VERSION,
        request["backup_set_id"],
        request["source_manifest_sha256"],
        TRANSFORM_VERSION,
    )
    if version is None or int(version[0]) != LEDGER_SCHEMA_VERSION:
        raise ConversionError("conversion_ledger_version_invalid")
    if metadata is None or tuple(metadata) != expected:
        raise ConversionError("conversion_ledger_identity_mismatch")
    integrity = ledger.execute("PRAGMA integrity_check").fetchone()
    foreign_keys = ledger.execute("PRAGMA foreign_key_check").fetchall()
    if integrity is None or str(integrity[0]) != "ok" or foreign_keys:
        raise ConversionError("conversion_ledger_integrity_failed")


def _verify_projected_artifacts(stage: Path, ledger: sqlite3.Connection) -> None:
    rows = ledger.execute(
        "SELECT workspace_id, target_key_json FROM row_crosswalk "
        "WHERE transform_status='projected' AND target_store=?",
        (PROJECTED_STORE,),
    )
    for workspace_id, key_json in rows:
        try:
            digest = json.loads(str(key_json))
        except json.JSONDecodeError as error:
            raise ConversionError("crosswalk_target_key_invalid") from error
        if not isinstance(digest, str) or _SHA256.fullmatch(digest) is None:
            raise ConversionError("crosswalk_target_key_invalid")
        target_root = _target_workspace(stage, str(workspace_id))
        store = InternalArchiveSourceStore.open_readonly(
            target_root, max_bytes=DEFAULT_MAX_BYTES
        )
        store.read_raw(digest)


def _verify_output_tree(
    stage: Path, request: dict[str, Any], ledger: sqlite3.Connection
) -> None:
    expected_files = {
        "request.json",
        "migration-ledger.sqlite3",
        "conversion-report.json",
    }
    expected_directories = {"internal", "internal/workspaces"}
    import_state_path = ensure_safe_child(
        stage, LEGACY_SOURCE_HISTORY_IMPORT_STATE_FILE
    )
    if import_state_path.exists():
        if not is_regular_file(import_state_path):
            raise ConversionError("conversion_stage_file_unsafe")
        import_state = load_json(import_state_path)
        if (
            import_state.get("schema_version")
            != LEGACY_SOURCE_HISTORY_IMPORT_STATE_VERSION
            or import_state.get("status") != "complete"
            or import_state.get("backup_set_id") != request.get("backup_set_id")
            or import_state.get("archive_count")
            != len(request.get("archive_selections", []))
            or not isinstance(import_state.get("operation_sha256"), str)
            or _SHA256.fullmatch(str(import_state["operation_sha256"])) is None
        ):
            raise ConversionError("history_import_incomplete")
        expected_files.add(LEGACY_SOURCE_HISTORY_IMPORT_STATE_FILE)
    workspace_ids: set[str] = set()
    for selection in request.get("archive_selections", []):
        if not isinstance(selection, dict):
            raise ConversionError("conversion_request_invalid")
        workspace_id = str(selection.get("workspace_id", ""))
        if not workspace_id or workspace_id in workspace_ids:
            raise ConversionError("conversion_request_invalid")
        workspace_ids.add(workspace_id)
        expected_files.add(f"internal/workspaces/{workspace_id}/source-store.sqlite3")
        expected_directories.add(f"internal/workspaces/{workspace_id}")
        expected_directories.add(f"internal/workspaces/{workspace_id}/raw")

    projected: dict[str, set[str]] = {
        workspace_id: set() for workspace_id in workspace_ids
    }
    rows = ledger.execute(
        "SELECT workspace_id, target_key_json FROM row_crosswalk "
        "WHERE transform_status='projected' AND target_store=?",
        (PROJECTED_STORE,),
    )
    for workspace_id, target_key in rows:
        selected_workspace = str(workspace_id)
        if selected_workspace not in projected:
            raise ConversionError("crosswalk_workspace_not_selected")
        try:
            digest = json.loads(str(target_key))
        except json.JSONDecodeError as error:
            raise ConversionError("crosswalk_target_key_invalid") from error
        if not isinstance(digest, str) or _SHA256.fullmatch(digest) is None:
            raise ConversionError("crosswalk_target_key_invalid")
        projected[selected_workspace].add(digest)
        expected_files.add(f"internal/workspaces/{selected_workspace}/raw/{digest}.bin")
        expected_directories.add(f"internal/workspaces/{selected_workspace}/raw")

    actual_files: set[str] = set()
    actual_directories: set[str] = set()
    for current, directory_names, file_names in os.walk(
        stage, topdown=True, followlinks=False
    ):
        current_path = Path(current)
        for name in directory_names:
            child = current_path / name
            if _is_link_or_junction(child):
                raise ConversionError("conversion_stage_contains_link")
            actual_directories.add(child.relative_to(stage).as_posix())
        for name in file_names:
            child = current_path / name
            if _is_link_or_junction(child) or not is_regular_file(child):
                raise ConversionError("conversion_stage_file_unsafe")
            actual_files.add(child.relative_to(stage).as_posix())
    if actual_files != expected_files or actual_directories != expected_directories:
        raise ConversionError("conversion_stage_inventory_mismatch")

    for workspace_id, digests in projected.items():
        target_root = _target_workspace(stage, workspace_id)
        store = InternalArchiveSourceStore.open_readonly(
            target_root, max_bytes=DEFAULT_MAX_BYTES
        )
        if store.workspace_id != workspace_id:
            raise ConversionError("existing_target_workspace_id_conflict")
        with closing(_open_ledger_readonly(store.database_path)) as target:
            records = target.execute(
                "SELECT sha256, size_bytes, relative_path FROM raw_artifacts"
            ).fetchall()
        observed = {str(row[0]) for row in records}
        if observed != digests:
            raise ConversionError("target_artifact_inventory_mismatch")
        for row in records:
            digest = str(row[0])
            if str(row[2]) != f"raw/{digest}.bin":
                raise ConversionError("target_artifact_path_mismatch")
            content = store.read_raw(digest)
            if len(content) != int(row[1]):
                raise ConversionError("target_artifact_size_mismatch")


def _is_link_or_junction(path: Path) -> bool:
    try:
        is_junction = getattr(path, "is_junction", None)
        return path.is_symlink() or bool(is_junction and is_junction())
    except OSError:
        return True


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
