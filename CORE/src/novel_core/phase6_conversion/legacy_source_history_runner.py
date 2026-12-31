"""Copy a B2 stage and import legacy history into the independent copy."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from novel_core.phase6_backup.models import (
    BackupError,
    atomic_write_json,
    canonical_json_bytes,
    ensure_safe_child,
    is_regular_file,
    load_json,
    path_is_within,
    safe_relative_path,
    sha256_file,
)
from novel_core.phase6_conversion.legacy_source_history import (
    import_legacy_source_history_stage,
)
from novel_core.phase6_conversion.legacy_source_history_progress import (
    LegacyHistoryReporter,
    ProgressCallback,
)
from novel_core.phase6_conversion.models import (
    LEGACY_SOURCE_HISTORY_IMPORT_STATE_FILE,
    ConversionError,
)

_COPY_STATE_VERSION = 1
_COPY_CHUNK_BYTES = 8 * 1024 * 1024


class LegacyHistoryRunError(RuntimeError):
    def __init__(self, code: str, *, phase: str) -> None:
        super().__init__(code)
        self.code = code
        self.phase = phase

    @property
    def exit_code(self) -> int:
        if self.phase == "preflight":
            return 2
        if self.phase == "copy" and self.code in {"copy_failed", "insufficient_space"}:
            return 3
        if self.phase in {"copy", "import", "verify"}:
            return 4
        return 5


def partial_copy_path(copy_path: Path) -> Path:
    return Path(f"{copy_path}.partial")


def copy_state_path(copy_path: Path) -> Path:
    return Path(f"{copy_path}.copy-state.json")


def default_log_path(copy_path: Path) -> Path:
    return copy_path.with_name(
        f"{copy_path.name}.legacy-history-{time.time_ns()}.jsonl"
    )


def run_legacy_source_history_stage(
    *,
    source_stage: Path,
    conversion_stage: Path,
    copy_path: Path,
    fetch_source_bindings: Mapping[str, Mapping[int, int]] | None = None,
    log_path: Path | None = None,
    heartbeat_seconds: int = 30,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    if heartbeat_seconds < 1:
        raise LegacyHistoryRunError("arguments_invalid", phase="preflight")
    source = _existing_directory(source_stage)
    conversion = _existing_directory(conversion_stage)
    destination = _destination(copy_path)
    bindings = _normalize_bindings(
        {} if fetch_source_bindings is None else fetch_source_bindings
    )
    request, selections, manifest_hash = _load_request(source, conversion)
    files, directories = _copy_inventory(conversion)
    _validate_paths(source, conversion, destination)
    selected_assets = {asset_id for asset_id, _workspace_id in selections}
    if set(bindings) - selected_assets:
        raise LegacyHistoryRunError("binding_scope_mismatch", phase="preflight")
    identity = _identity(
        source,
        conversion,
        request,
        manifest_hash,
        files,
        bindings,
    )
    chosen_log = _log_destination(
        log_path or default_log_path(destination), source, conversion, destination
    )
    total_bytes = sum(int(item["size_bytes"]) for item in files)
    reporter = LegacyHistoryReporter(
        chosen_log,
        started=started,
        heartbeat_seconds=heartbeat_seconds,
        total_files=len(files),
        total_bytes=total_bytes,
        total_archives=len(selections),
        progress_callback=progress_callback,
    )
    try:
        reporter.start()
    except OSError as error:
        raise LegacyHistoryRunError("log_unavailable", phase="preflight") from error

    try:
        reporter.set_phase("copy")
        copy_result = _copy_stage(
            conversion,
            destination,
            files,
            directories,
            identity,
            total_bytes,
            reporter,
        )
        reporter.set_phase("import")
        imported = import_legacy_source_history_stage(
            source_stage=source,
            conversion_stage=conversion,
            output_stage_copy=destination,
            selections=dict(selections),
            fetch_source_bindings=bindings,
            progress_callback=reporter.archive_progress,
        )
        summary = _summary(
            imported,
            copy_result,
            bindings,
            time.monotonic() - started,
            chosen_log,
        )
        reporter.finish("run_complete")
        return summary
    except LegacyHistoryRunError as error:
        if error.phase == "copy" and error.code not in {
            "copy_identity_conflict",
            "copy_destination_exists",
            "copy_state_invalid",
        }:
            _mark_incomplete(copy_state_path(destination), identity)
        reporter.finish("run_failed", reason=error.code)
        raise
    except (BackupError, ConversionError, OSError, TypeError, ValueError) as error:
        phase = reporter.phase
        if phase == "copy":
            _mark_incomplete(copy_state_path(destination), identity)
        code = (
            "copy_failed"
            if phase == "copy" and isinstance(error, OSError)
            else error.code
            if isinstance(error, (BackupError, ConversionError))
            else "operation_failed"
        )
        reporter.finish("run_failed", reason=code, exception_type=type(error).__name__)
        raise LegacyHistoryRunError(code, phase=phase) from error
    except Exception as error:
        phase = reporter.phase
        if phase == "copy":
            _mark_incomplete(copy_state_path(destination), identity)
        reporter.finish(
            "run_failed", reason="unexpected_error", exception_type=type(error).__name__
        )
        raise LegacyHistoryRunError("unexpected_error", phase=phase) from error
    finally:
        reporter.close()


def verify_legacy_source_history_copy(copy_path: Path) -> dict[str, Any]:
    destination = _destination(copy_path)
    state_path = copy_state_path(destination)
    if (
        not destination.is_dir()
        or destination.is_symlink()
        or not state_path.is_file()
        or state_path.is_symlink()
    ):
        raise LegacyHistoryRunError("copy_not_complete", phase="verify")
    state = _state(state_path)
    if state.get("status") != "complete" or not state.get("identity_sha256"):
        raise LegacyHistoryRunError("copy_not_complete", phase="verify")
    import_path = ensure_safe_child(
        destination, LEGACY_SOURCE_HISTORY_IMPORT_STATE_FILE
    )
    if import_path.is_symlink() or not is_regular_file(import_path):
        raise LegacyHistoryRunError("history_import_incomplete", phase="verify")
    imported = load_json(import_path)
    archive_count = imported.get("archive_count")
    if (
        imported.get("status") != "complete"
        or not imported.get("operation_sha256")
        or not isinstance(archive_count, int)
        or isinstance(archive_count, bool)
        or archive_count < 1
    ):
        raise LegacyHistoryRunError("history_import_incomplete", phase="verify")
    return {
        "status": "complete",
        "archive_count": archive_count,
        "validation_scope": "completion_markers_only",
    }


def _load_request(
    source: Path, conversion: Path
) -> tuple[dict[str, Any], tuple[tuple[str, str], ...], str]:
    manifest_path = ensure_safe_child(source, "backup-manifest.json")
    request = load_json(ensure_safe_child(conversion, "request.json"))
    manifest = load_json(manifest_path)
    manifest_hash = sha256_file(manifest_path)[1]
    if (
        request.get("backup_set_id") != manifest.get("backup_set_id")
        or request.get("source_manifest_sha256") != manifest_hash
    ):
        raise LegacyHistoryRunError("source_request_mismatch", phase="preflight")
    raw = request.get("archive_selections")
    if not isinstance(raw, list) or not raw:
        raise LegacyHistoryRunError("archive_selection_invalid", phase="preflight")
    selections: list[tuple[str, str]] = []
    assets: set[str] = set()
    workspaces: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise LegacyHistoryRunError("archive_selection_invalid", phase="preflight")
        asset = item.get("asset_id")
        workspace = item.get("workspace_id")
        if (
            not isinstance(asset, str)
            or not isinstance(workspace, str)
            or asset in assets
            or workspace in workspaces
        ):
            raise LegacyHistoryRunError("archive_selection_invalid", phase="preflight")
        assets.add(asset)
        workspaces.add(workspace)
        selections.append((asset, workspace))
    return request, tuple(selections), manifest_hash


def _normalize_bindings(value: Mapping[str, Any]) -> dict[str, dict[int, int]]:
    if not isinstance(value, Mapping):
        raise LegacyHistoryRunError("bindings_invalid", phase="preflight")
    result: dict[str, dict[int, int]] = {}
    for asset, entries in value.items():
        if not isinstance(asset, str) or not isinstance(entries, Mapping):
            raise LegacyHistoryRunError("bindings_invalid", phase="preflight")
        normalized: dict[int, int] = {}
        for fetch, seed in entries.items():
            if (
                isinstance(fetch, bool)
                or isinstance(seed, bool)
                or not isinstance(seed, int)
            ):
                raise LegacyHistoryRunError("bindings_invalid", phase="preflight")
            try:
                fetch_id = int(fetch)
            except (TypeError, ValueError) as error:
                raise LegacyHistoryRunError(
                    "bindings_invalid", phase="preflight"
                ) from error
            if fetch_id < 1 or seed < 1 or fetch_id in normalized:
                raise LegacyHistoryRunError("bindings_invalid", phase="preflight")
            normalized[fetch_id] = seed
        result[asset] = normalized
    return result


def _copy_inventory(
    root: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    files: list[dict[str, Any]] = []
    directories: list[dict[str, Any]] = []
    for base, dir_names, file_names in os.walk(root, followlinks=False):
        parent = Path(base)
        for name in sorted(dir_names):
            item = parent / name
            if item.is_symlink():
                raise LegacyHistoryRunError(
                    "source_tree_unsupported", phase="preflight"
                )
            directories.append({"relative_path": item.relative_to(root).as_posix()})
        for name in sorted(file_names):
            item = parent / name
            if item.is_symlink() or not item.is_file():
                raise LegacyHistoryRunError(
                    "source_tree_unsupported", phase="preflight"
                )
            stat = item.stat()
            files.append(
                {
                    "relative_path": item.relative_to(root).as_posix(),
                    "size_bytes": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                }
            )
    files.sort(key=lambda item: str(item["relative_path"]))
    directories.sort(key=lambda item: str(item["relative_path"]))
    return files, directories


def _identity(
    source: Path,
    conversion: Path,
    request: dict[str, Any],
    manifest_hash: str,
    files: list[dict[str, Any]],
    bindings: dict[str, dict[int, int]],
) -> str:
    material = {
        "version": _COPY_STATE_VERSION,
        "source_stage": str(source),
        "conversion_stage": str(conversion),
        "manifest_sha256": manifest_hash,
        "request_sha256": hashlib.sha256(canonical_json_bytes(request)).hexdigest(),
        "files": files,
        "bindings": {
            asset: [[fetch, seed] for fetch, seed in sorted(pairs.items())]
            for asset, pairs in sorted(bindings.items())
        },
    }
    return hashlib.sha256(canonical_json_bytes(material)).hexdigest()


def _copy_stage(
    source: Path,
    destination: Path,
    files: list[dict[str, Any]],
    directories: list[dict[str, Any]],
    identity: str,
    total_bytes: int,
    reporter: LegacyHistoryReporter,
) -> dict[str, Any]:
    partial = partial_copy_path(destination)
    state_path = copy_state_path(destination)
    state: dict[str, Any]
    if state_path.exists():
        state = _state(state_path)
        if state.get("identity_sha256") != identity:
            raise LegacyHistoryRunError("copy_identity_conflict", phase="copy")
        if (
            state.get("status") == "complete"
            and destination.is_dir()
            and not destination.is_symlink()
        ):
            reporter.copy_progress(
                int(state.get("copied_files", 0)), int(state.get("copied_bytes", 0))
            )
            return _copy_result(state)
        if state.get("status") == "ready_to_publish":
            if not destination.exists() and partial.is_dir():
                partial.rename(destination)
            if not destination.is_dir() or destination.is_symlink():
                raise LegacyHistoryRunError("copy_state_invalid", phase="copy")
            state["status"] = "complete"
            atomic_write_json(state_path, state)
            reporter.copy_progress(
                int(state.get("copied_files", 0)), int(state.get("copied_bytes", 0))
            )
            return _copy_result(state)
        if state.get("status") not in {"copying", "incomplete"}:
            raise LegacyHistoryRunError("copy_state_invalid", phase="copy")
        if destination.exists():
            raise LegacyHistoryRunError("copy_destination_exists", phase="copy")
    else:
        if destination.exists() or partial.exists():
            raise LegacyHistoryRunError("copy_destination_exists", phase="copy")
        state = {
            "schema_version": _COPY_STATE_VERSION,
            "identity_sha256": identity,
            "status": "incomplete",
            "copied_files": 0,
            "copied_bytes": 0,
        }
    if partial.exists() and (partial.is_symlink() or not partial.is_dir()):
        raise LegacyHistoryRunError("copy_partial_invalid", phase="copy")
    existing_bytes = _directory_bytes(partial) if partial.exists() else 0
    required_bytes = max(0, total_bytes - existing_bytes)
    if shutil.disk_usage(destination.parent).free < required_bytes:
        raise LegacyHistoryRunError("insufficient_space", phase="copy")
    if not partial.exists():
        partial.mkdir()
    state.update({"status": "copying", "copied_files": 0, "copied_bytes": 0})
    atomic_write_json(state_path, state)
    reporter.copy_progress(0, 0)

    for item in directories:
        ensure_safe_child(partial, safe_relative_path(item["relative_path"])).mkdir(
            parents=True, exist_ok=True
        )
    copied_bytes = 0
    for index, item in enumerate(files, start=1):
        relative = safe_relative_path(item["relative_path"])
        source_file = ensure_safe_child(source, relative)
        target_file = ensure_safe_child(partial, relative)
        target_file.parent.mkdir(parents=True, exist_ok=True)
        stat = source_file.stat()
        if stat.st_size != int(item["size_bytes"]) or stat.st_mtime_ns != int(
            item["mtime_ns"]
        ):
            raise LegacyHistoryRunError("copy_source_changed", phase="copy")

        def report_copy_progress(
            bytes_for_file: int,
            copy_count: int = index - 1,
            bytes_before: int = copied_bytes,
        ) -> None:
            reporter.copy_progress(copy_count, bytes_before + bytes_for_file)

        _copy_file(
            source_file,
            target_file,
            report_copy_progress,
        )
        copied_bytes += int(item["size_bytes"])
        state.update(
            {"copied_files": index, "copied_bytes": copied_bytes, "status": "copying"}
        )
        atomic_write_json(state_path, state)
        reporter.copy_progress(index, copied_bytes)
    for relative in reversed([str(item["relative_path"]) for item in directories]):
        shutil.copystat(
            ensure_safe_child(source, relative),
            ensure_safe_child(partial, relative),
            follow_symlinks=False,
        )
    shutil.copystat(source, partial, follow_symlinks=False)
    state["status"] = "ready_to_publish"
    atomic_write_json(state_path, state)
    partial.rename(destination)
    state["status"] = "complete"
    atomic_write_json(state_path, state)
    return _copy_result(state)


def _copy_file(
    source: Path,
    target: Path,
    progress: Callable[[int], None],
) -> None:
    before = source.stat()
    copied = 0
    with source.open("rb", buffering=0) as input_stream:
        with target.open("wb", buffering=0) as output_stream:
            while chunk := input_stream.read(_COPY_CHUNK_BYTES):
                output_stream.write(chunk)
                copied += len(chunk)
                progress(copied)
            output_stream.flush()
            os.fsync(output_stream.fileno())
    after = source.stat()
    if (
        before.st_size != copied
        or after.st_size != before.st_size
        or after.st_mtime_ns != before.st_mtime_ns
    ):
        raise LegacyHistoryRunError("copy_source_changed", phase="copy")
    shutil.copystat(source, target, follow_symlinks=False)


def _directory_bytes(root: Path) -> int:
    total = 0
    for base, dir_names, file_names in os.walk(root, followlinks=False):
        if any((Path(base) / name).is_symlink() for name in dir_names):
            raise LegacyHistoryRunError("copy_partial_invalid", phase="copy")
        for name in file_names:
            item = Path(base) / name
            if item.is_symlink() or not item.is_file():
                raise LegacyHistoryRunError("copy_partial_invalid", phase="copy")
            total += item.stat().st_size
    return total


def _validate_paths(source: Path, conversion: Path, destination: Path) -> None:
    if not destination.parent.is_dir():
        raise LegacyHistoryRunError("copy_parent_missing", phase="preflight")
    if path_is_within(source, conversion) or path_is_within(conversion, source):
        raise LegacyHistoryRunError("input_stages_overlap", phase="preflight")
    for protected in (source, conversion):
        for candidate in (
            destination,
            partial_copy_path(destination),
            copy_state_path(destination),
        ):
            if path_is_within(candidate, protected) or path_is_within(
                protected, candidate
            ):
                raise LegacyHistoryRunError(
                    "copy_path_overlaps_input", phase="preflight"
                )


def _log_destination(
    path: Path, source: Path, conversion: Path, destination: Path
) -> Path:
    if not path.name:
        raise LegacyHistoryRunError("log_path_unavailable", phase="preflight")
    try:
        resolved = path.parent.resolve(strict=True) / path.name
        if not resolved.parent.is_dir():
            raise LegacyHistoryRunError("log_path_unavailable", phase="preflight")
        try:
            mode = resolved.lstat().st_mode
        except FileNotFoundError:
            mode = None
        if mode is not None and not stat.S_ISREG(mode):
            raise LegacyHistoryRunError("log_path_unavailable", phase="preflight")
    except OSError as error:
        raise LegacyHistoryRunError(
            "log_path_unavailable", phase="preflight"
        ) from error
    for protected in (
        source,
        conversion,
        destination,
        partial_copy_path(destination),
        copy_state_path(destination),
    ):
        if path_is_within(resolved, protected):
            raise LegacyHistoryRunError("log_path_overlaps_stage", phase="preflight")
    return resolved


def _existing_directory(path: Path) -> Path:
    resolved = path.resolve(strict=True)
    if not resolved.is_dir() or path.is_symlink():
        raise LegacyHistoryRunError("stage_unavailable", phase="preflight")
    return resolved


def _destination(path: Path) -> Path:
    if not path.name:
        raise LegacyHistoryRunError("copy_path_invalid", phase="preflight")
    parent = path.parent.resolve(strict=True)
    if not parent.is_dir():
        raise LegacyHistoryRunError("copy_parent_missing", phase="preflight")
    return parent / path.name


def _state(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not is_regular_file(path):
        raise LegacyHistoryRunError("copy_state_invalid", phase="copy")
    try:
        state = load_json(path)
    except (BackupError, OSError, TypeError, ValueError) as error:
        raise LegacyHistoryRunError("copy_state_invalid", phase="copy") from error
    if state.get("schema_version") != _COPY_STATE_VERSION:
        raise LegacyHistoryRunError("copy_state_invalid", phase="copy")
    return state


def _mark_incomplete(path: Path, identity: str) -> None:
    try:
        state = _state(path)
        if (
            state.get("identity_sha256") == identity
            and state.get("status") == "copying"
        ):
            state["status"] = "incomplete"
            atomic_write_json(path, state)
    except LegacyHistoryRunError, BackupError, OSError, TypeError, ValueError:
        return


def _summary(
    imported: dict[str, Any],
    copy_result: dict[str, Any],
    bindings: dict[str, dict[int, int]],
    elapsed: float,
    log_path: Path,
) -> dict[str, Any]:
    archives = imported.get("archives", [])
    return {
        "status": imported.get("status"),
        "copy_status": copy_result["copy_status"],
        "copied_file_count": copy_result["copied_file_count"],
        "copied_bytes": copy_result["copied_bytes"],
        "archive_count": imported.get("archive_count", 0),
        "seed_record_count": sum(int(item.get("seed_count", 0)) for item in archives),
        "fetch_record_count": sum(int(item.get("fetch_count", 0)) for item in archives),
        "raw_reference_count": sum(
            int(item.get("raw_reference_count", 0)) for item in archives
        ),
        "projected_capture_count": sum(
            int(item.get("projected_capture_count", 0)) for item in archives
        ),
        "fetch_bindings_count": sum(len(items) for items in bindings.values()),
        "elapsed_seconds": round(elapsed, 3),
        "log_file": str(log_path),
    }


def _copy_result(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "copy_status": "complete",
        "copied_file_count": int(state.get("copied_files", 0)),
        "copied_bytes": int(state.get("copied_bytes", 0)),
    }
