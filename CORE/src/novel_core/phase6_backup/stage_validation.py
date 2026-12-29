from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from novel_core.phase6_backup.manifest_support import (
    _check_raw_references,
    _checks_from_database_results,
    _project_metadata_check_at_root,
    _registry_resolution,
    _summary_check,
    _verify_database_records,
    _verify_files,
)
from novel_core.phase6_backup.models import (
    BackupError,
    dump_redacted_report,
    ensure_safe_child,
    is_regular_file,
    load_json,
    safe_relative_path,
    sha256_file,
)


def validate_stage_contents(
    stage: Path,
    backup_manifest_path: Path,
    manifest: dict[str, Any],
    *,
    report_optional: bool = False,
    allow_operation_state: bool = False,
) -> dict[str, dict[str, Any]]:
    files = manifest.get("files")
    databases = manifest.get("databases")
    if not isinstance(files, list) or not isinstance(databases, list):
        raise BackupError("manifest_inventory_invalid")

    stage_manifest = ensure_safe_child(stage, "backup-manifest.json")
    if not is_regular_file(stage_manifest):
        raise BackupError("stage_manifest_evidence_missing")
    if sha256_file(stage_manifest) != sha256_file(backup_manifest_path):
        raise BackupError("stage_manifest_evidence_mismatch")

    file_check = _verify_files(stage, files)
    database_results = _verify_database_records(stage, files, databases)
    registry_result = _registry_resolution(manifest, database_results)
    checks = _checks_from_database_results(database_results, registry_result)
    raw_results = _check_raw_references(database_results, files)
    checks["raw_artifacts"] = _summary_check(raw_results)
    checks["project_metadata"] = _project_metadata_check_at_root(
        stage, database_results, files
    )
    checks["stage_file_hashes"] = file_check
    checks["unexpected_files"] = _stage_unexpected_file_check(
        stage,
        files,
        report_optional=report_optional,
        allow_operation_state=allow_operation_state,
    )
    return checks


def validate_restore_report(
    stage: Path,
    manifest: dict[str, Any],
    checks: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    files = manifest["files"]
    databases = manifest["databases"]
    expected = dump_redacted_report(
        status="complete",
        backup_set_id=str(manifest["backup_set_id"]),
        file_count=len(files),
        database_count=len(databases),
        bytes_total=sum(int(item["size_bytes"]) for item in files),
        checks=checks,
    )
    report_path = ensure_safe_child(stage, "restore-report.json")
    if not is_regular_file(report_path) or load_json(report_path) != expected:
        raise BackupError("restore_report_verification_failed")
    return expected


def _stage_unexpected_file_check(
    stage: Path,
    files: list[dict[str, Any]],
    *,
    report_optional: bool,
    allow_operation_state: bool,
) -> dict[str, Any]:
    allowed = {safe_relative_path(item.get("backup_relative_path")) for item in files}
    allowed.add("backup-manifest.json")
    allowed.add("restore-report.json")
    required = set(allowed)
    if report_optional:
        required.discard("restore-report.json")
    if allow_operation_state:
        allowed.add("operation-state.json")
        required.add("operation-state.json")

    actual: set[str] = set()
    for current, directory_names, file_names in os.walk(
        stage, topdown=True, followlinks=False, onerror=_raise_walk_error
    ):
        current_path = Path(current)
        directory_names.sort()
        file_names.sort()
        for name in directory_names + file_names:
            child = current_path / name
            if _is_link_or_junction(child):
                raise BackupError("stage_tree_contains_link")
        actual.update(
            (current_path / name).relative_to(stage).as_posix() for name in file_names
        )

    unexpected_count = len(actual - allowed)
    missing_count = len(required - actual)
    failure_count = unexpected_count + missing_count
    return {
        "status": "ok" if failure_count == 0 else "failed",
        "unexpected_file_count": unexpected_count,
        "missing_file_count": missing_count,
    }


def _is_link_or_junction(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(is_junction and is_junction())
    except OSError:
        return True


def _raise_walk_error(error: OSError) -> None:
    raise BackupError("stage_tree_read_failed") from error
