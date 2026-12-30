from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

from novel_core.phase6_backup.inventory import inventory_sources
from novel_core.phase6_backup.manifest import _build_manifest
from novel_core.phase6_backup.manifest_support import (
    _check_raw_references,
    _checks_from_database_results,
    _manifest_report,
    _project_metadata_check_at_root,
    _registry_resolution,
    _restore_plan,
    _root_records,
    _roots_from_manifest,
    _same_roots,
    _summary_check,
    _unexpected_files,
    _validate_manifest_header,
    _verify_database_records,
    _verify_files,
)
from novel_core.phase6_backup.models import (
    AssetCandidate,
    BackupError,
    OperationResult,
    SourceRoot,
    _failure_diagnostics,
    _set_failure_context,
    atomic_write_json,
    check_capacity,
    dump_redacted_report,
    ensure_no_links,
    ensure_safe_child,
    is_regular_file,
    load_json,
    path_is_within,
    quiescence_evidence_sha256,
    sha256_file,
    sha256_stream_copy,
    utc_now,
    validate_destination,
    validate_quiescence_evidence,
)
from novel_core.phase6_backup.stage_validation import (
    validate_restore_report,
    validate_stage_contents,
)


def backup_set(
    *,
    roots: tuple[SourceRoot, ...],
    destination_root: Path,
    backup_set_id: str,
    evidence: dict[str, Any],
    resume: bool = False,
) -> OperationResult:
    selected_id = _normalize_uuid(backup_set_id)
    inventory = inventory_sources(roots)
    destination = validate_destination(destination_root, inventory.roots)
    final_path = destination / selected_id
    work_path = destination / f".{selected_id}.wip"
    _ensure_operation_path(final_path)
    _ensure_operation_path(work_path)
    validate_quiescence_evidence(evidence, inventory.roots)
    check_capacity(destination, inventory.estimated_bytes)

    if final_path.exists():
        existing = verify_backup(final_path)
        manifest = load_json(final_path / "manifest.json")
        if not _same_roots(manifest.get("source_roots"), inventory.roots):
            raise BackupError("backup_set_id_already_used_for_other_roots")
        return OperationResult(
            status=existing["status"],
            backup_set_id=selected_id,
            path=final_path,
            reused_existing=True,
        )

    plan = _plan_assets(inventory.assets)
    if work_path.exists():
        if not resume:
            raise BackupError("incomplete_backup_requires_resume_or_discard")
        state = _load_operation_state(work_path, "backup", selected_id)
        if state.get("expected_assets") != plan:
            raise BackupError("resume_source_inventory_changed")
        if state.get("source_roots") != _root_records(inventory.roots):
            raise BackupError("resume_source_roots_changed")
        if state.get("evidence_sha256") != quiescence_evidence_sha256(evidence):
            raise BackupError("resume_quiescence_evidence_changed")
        copied = _validated_copied_set(work_path, state)
    else:
        if resume:
            raise BackupError("no_incomplete_backup_to_resume")
        destination.mkdir(parents=True, exist_ok=True)
        _ensure_operation_path(destination)
        work_path.mkdir()
        copied = set()
        state = {
            "operation_kind": "backup",
            "backup_set_id": selected_id,
            "status": "in_progress",
            "created_at_utc": utc_now(),
            "source_roots": _root_records(inventory.roots),
            "evidence_sha256": quiescence_evidence_sha256(evidence),
            "expected_assets": plan,
            "copied_asset_ids": [],
        }
        atomic_write_json(work_path / "operation-state.json", state)

    failure_context: dict[str, Any] = {"phase_code": "copy_prepare"}
    try:
        _copy_plan(
            work_path, inventory.assets, plan, copied, state, work_path, failure_context
        )
        _set_failure_context(failure_context, "backup_finalize")
        _assert_source_set_unchanged(inventory.assets, plan)
        manifest = _build_manifest(
            backup_set_id=selected_id,
            inventory=inventory,
            plan=plan,
            evidence=evidence,
            backup_root=work_path,
            started_at_utc=str(state["created_at_utc"]),
        )
        report = _manifest_report(manifest)
        atomic_write_json(work_path / "manifest.json", manifest)
        atomic_write_json(work_path / "report.json", report)
        (work_path / "operation-state.json").unlink(missing_ok=True)
        _publish_directory(work_path, final_path)
        return OperationResult(
            status=str(manifest["status"]), backup_set_id=selected_id, path=final_path
        )
    except Exception as exc:
        state["status"] = "incomplete"
        state["last_error_code"] = _error_code(exc)
        state["updated_at_utc"] = utc_now()
        state.update(_failure_diagnostics(exc, failure_context))
        try:
            atomic_write_json(work_path / "operation-state.json", state)
        except Exception:
            pass
        if isinstance(exc, BackupError):
            raise
        raise BackupError("backup_operation_failed") from exc


def verify_backup(backup_path: Path) -> dict[str, Any]:
    ensure_no_links(backup_path)
    root = backup_path.resolve(strict=True)
    if not root.is_dir() or root.is_symlink():
        raise BackupError("backup_path_invalid")
    _ensure_operation_path(root)
    manifest = load_json(root / "manifest.json")
    _validate_manifest_header(manifest)
    files = manifest.get("files")
    databases = manifest.get("databases")
    if not isinstance(files, list) or not isinstance(databases, list):
        raise BackupError("manifest_inventory_invalid")

    file_results = _verify_files(root, files)
    database_results = _verify_database_records(root, files, databases)
    registry_result = _registry_resolution(manifest, database_results)
    check_results = _checks_from_database_results(database_results, registry_result)
    raw_results = _check_raw_references(database_results, files)
    check_results["raw_artifacts"] = _summary_check(raw_results)
    check_results["project_metadata"] = _project_metadata_check_at_root(
        root, database_results, files
    )
    check_results["file_hashes"] = file_results
    unexpected_files = _unexpected_files(root, files)
    if unexpected_files:
        check_results["unexpected_files"] = {
            "status": "failed",
            "count": unexpected_files,
        }
    else:
        check_results["unexpected_files"] = {"status": "ok", "count": 0}
    all_ok = all(item.get("status") == "ok" for item in check_results.values())
    status = (
        "complete" if all_ok and manifest.get("status") == "complete" else "partial"
    )
    return dump_redacted_report(
        status=status,
        backup_set_id=str(manifest["backup_set_id"]),
        file_count=len(files),
        database_count=len(databases),
        bytes_total=sum(int(item.get("size_bytes", 0)) for item in files),
        checks={
            "manifest_file_hashes": file_results,
            "database_validation": check_results,
        },
    )


def restore_stage(
    *,
    backup_path: Path,
    stage_path: Path,
    resume: bool = False,
) -> OperationResult:
    ensure_no_links(backup_path)
    backup = backup_path.resolve(strict=True)
    verification = verify_backup(backup)
    manifest = load_json(backup / "manifest.json")
    backup_set_id = _normalize_uuid(str(manifest["backup_set_id"]))
    if verification["status"] != "complete":
        raise BackupError("backup_set_not_complete")

    source_roots = _roots_from_manifest(manifest)
    stage = validate_destination(stage_path, source_roots)
    if path_is_within(stage, backup) or path_is_within(backup, stage):
        raise BackupError("backup_stage_overlap")
    if stage.name in {"", ".", ".."}:
        raise BackupError("invalid_stage_name")
    stage_parent = stage.parent
    work = restore_work_path(stage, backup_set_id)
    _ensure_operation_path(stage)
    _ensure_operation_path(work)
    files = manifest["files"]
    size_total = sum(int(item["size_bytes"]) for item in files)
    check_capacity(stage_parent, size_total)

    if stage.exists():
        try:
            stage_checks = validate_stage_contents(
                stage, backup / "manifest.json", manifest
            )
            validate_restore_report(stage, manifest, stage_checks)
        except BackupError as exc:
            raise BackupError("existing_stage_verification_failed") from exc
        return OperationResult("complete", backup_set_id, stage, reused_existing=True)

    manifest_digest = sha256_file(backup / "manifest.json")[1]
    plan = _restore_plan(files)
    if work.exists():
        if not resume:
            raise BackupError("incomplete_restore_requires_resume_or_discard")
        state = _load_operation_state(work, "restore", backup_set_id)
        if state.get("manifest_sha256") != manifest_digest:
            raise BackupError("resume_backup_manifest_changed")
        if state.get("stage_path") != str(stage):
            raise BackupError("resume_stage_target_changed")
        if state.get("expected_assets") != plan:
            raise BackupError("resume_restore_inventory_changed")
        copied = _validated_copied_set(work, state)
    else:
        if resume:
            raise BackupError("no_incomplete_restore_to_resume")
        stage_parent.mkdir(parents=True, exist_ok=True)
        _ensure_operation_path(stage_parent)
        work.mkdir()
        copied = set()
        state = {
            "operation_kind": "restore",
            "backup_set_id": backup_set_id,
            "status": "in_progress",
            "created_at_utc": utc_now(),
            "manifest_sha256": manifest_digest,
            "stage_path": str(stage),
            "expected_assets": plan,
            "copied_asset_ids": [],
        }
        atomic_write_json(work / "operation-state.json", state)

    try:
        _copy_manifest_files(backup, work, files, plan, copied, state)
        backup_manifest_target = ensure_safe_child(work, "backup-manifest.json")
        if backup_manifest_target.exists():
            if sha256_file(backup_manifest_target) != sha256_file(
                backup / "manifest.json"
            ):
                raise BackupError("stage_manifest_evidence_mismatch")
        else:
            shutil.copyfile(backup / "manifest.json", backup_manifest_target)
        check_results = validate_stage_contents(
            work,
            backup / "manifest.json",
            manifest,
            report_optional=True,
            allow_operation_state=True,
        )
        if any(check.get("status") != "ok" for check in check_results.values()):
            state["status"] = "incomplete"
            state["updated_at_utc"] = utc_now()
            state["validation"] = check_results
            atomic_write_json(work / "operation-state.json", state)
            atomic_write_json(
                work / "restore-report.json",
                dump_redacted_report(
                    status="incomplete",
                    backup_set_id=backup_set_id,
                    file_count=len(files),
                    database_count=len(manifest["databases"]),
                    bytes_total=size_total,
                    checks=check_results,
                ),
            )
            raise BackupError("stage_validation_failed")

        report = dump_redacted_report(
            status="complete",
            backup_set_id=backup_set_id,
            file_count=len(files),
            database_count=len(manifest["databases"]),
            bytes_total=size_total,
            checks=check_results,
        )
        atomic_write_json(work / "restore-report.json", report)
        (work / "operation-state.json").unlink(missing_ok=True)
        final_checks = validate_stage_contents(work, backup / "manifest.json", manifest)
        validate_restore_report(work, manifest, final_checks)
        _publish_directory(work, stage)
        return OperationResult("complete", backup_set_id, stage)
    except Exception as exc:
        state["status"] = "incomplete"
        state["last_error_code"] = _error_code(exc)
        state["updated_at_utc"] = utc_now()
        atomic_write_json(work / "operation-state.json", state)
        if isinstance(exc, BackupError):
            raise
        raise BackupError("restore_operation_failed") from exc


def discard_incomplete(
    *,
    operation_kind: str,
    operation_id: str,
    work_path: Path,
) -> None:
    selected_id = _normalize_uuid(operation_id)
    if operation_kind not in {"backup", "restore"}:
        raise BackupError("invalid_operation_kind")
    ensure_no_links(work_path)
    candidate = work_path.resolve(strict=True)
    if operation_kind == "backup":
        expected_name = f".{selected_id}.wip"
        path_matches = candidate.name == expected_name
    else:
        expected_suffix = f".{selected_id}."
        path_matches = (
            candidate.name.startswith(expected_suffix)
            and candidate.name.endswith(".wip")
            and len(candidate.name) == len(expected_suffix) + 8 + len(".wip")
        )
    if not path_matches:
        raise BackupError("incomplete_operation_path_mismatch")
    state = _load_operation_state(candidate, operation_kind, selected_id)
    if state.get("status") not in {"in_progress", "incomplete"}:
        raise BackupError("operation_not_discardable")
    shutil.rmtree(candidate)


def restore_work_path(stage_path: Path, backup_set_id: str) -> Path:
    selected_id = _normalize_uuid(backup_set_id)
    stage = stage_path.resolve(strict=False)
    stage_tag = hashlib.sha256(str(stage).encode()).hexdigest()[:8]
    return stage.parent / f".{selected_id}.{stage_tag}.wip"


def _plan_assets(assets: tuple[AssetCandidate, ...]) -> list[dict[str, Any]]:
    plan: list[dict[str, Any]] = []
    for asset in assets:
        before = _stat_signature(asset.source_path)
        if before["size_bytes"] != asset.size_bytes:
            raise BackupError("source_changed_during_inventory")
        size, digest = sha256_file(asset.source_path)
        after = _stat_signature(asset.source_path)
        if before != after or size != asset.size_bytes:
            raise BackupError("source_changed_during_inventory")
        plan.append(
            {
                "asset_id": asset.asset_id,
                "backup_relative_path": asset.backup_relative_path,
                "size_bytes": size,
                "sha256": digest,
                "source_mtime_ns": after["mtime_ns"],
                "source_inode": after["inode"],
            }
        )
    return plan


def _copy_plan(
    work: Path,
    assets: tuple[AssetCandidate, ...],
    plan: list[dict[str, Any]],
    copied: set[str],
    state: dict[str, Any],
    state_root: Path,
    failure_context: dict[str, Any],
) -> None:
    by_id = {asset.asset_id: asset for asset in assets}
    part_root = state_root / ".parts"
    part_root.mkdir(exist_ok=True)
    for ordinal, record in enumerate(plan, start=1):
        asset_id = str(record["asset_id"])
        asset = by_id[asset_id]
        _set_failure_context(failure_context, "asset_copy", ordinal, asset.kind)
        target = ensure_safe_child(work, str(record["backup_relative_path"]))
        target.parent.mkdir(parents=True, exist_ok=True)
        if asset_id in copied and _matches(target, record):
            continue
        if target.exists():
            if not is_regular_file(target):
                raise BackupError("operation_path_tampered")
            if _matches(target, record):
                _record_copied(state_root, state, asset_id)
                copied.add(asset_id)
                continue
            raise BackupError("backup_operation_asset_mismatch")
        source_before = _stat_signature(asset.source_path)
        if source_before["mtime_ns"] != int(record["source_mtime_ns"]) or source_before[
            "inode"
        ] != int(record["source_inode"]):
            raise BackupError("source_changed_before_copy")
        part_path = part_root / f"{asset_id}.part"
        if part_path.exists():
            if not is_regular_file(part_path):
                raise BackupError("operation_path_tampered")
            part_path.unlink()
        copied_size, copied_digest = sha256_stream_copy(asset.source_path, part_path)
        source_after = _stat_signature(asset.source_path)
        if (
            source_before != source_after
            or copied_size != int(record["size_bytes"])
            or copied_digest != record["sha256"]
        ):
            part_path.unlink(missing_ok=True)
            raise BackupError("source_changed_during_copy")
        os.replace(part_path, target)
        _set_failure_context(failure_context, "state_write", ordinal, asset.kind)
        _record_copied(state_root, state, asset_id)
        copied.add(asset_id)
    _set_failure_context(failure_context, "copy_cleanup")
    if part_root.exists() and not any(part_root.iterdir()):
        part_root.rmdir()


def _copy_manifest_files(
    backup: Path,
    work: Path,
    files: list[dict[str, Any]],
    plan: list[dict[str, Any]],
    copied: set[str],
    state: dict[str, Any],
) -> None:
    for record in plan:
        asset_id = str(record["asset_id"])
        target = ensure_safe_child(work, str(record["backup_relative_path"]))
        target.parent.mkdir(parents=True, exist_ok=True)
        if asset_id in copied and _matches(target, record):
            continue
        source = ensure_safe_child(backup, str(record["backup_relative_path"]))
        if not _matches(source, record):
            raise BackupError("backup_file_changed_during_restore")
        if target.exists():
            if not is_regular_file(target):
                raise BackupError("operation_path_tampered")
            if _matches(target, record):
                _record_copied(work, state, asset_id)
                copied.add(asset_id)
                continue
            raise BackupError("restore_operation_asset_mismatch")
        part_root = work / ".parts"
        part_root.mkdir(exist_ok=True)
        part = part_root / f"{asset_id}.part"
        if part.exists():
            if not is_regular_file(part):
                raise BackupError("operation_path_tampered")
            part.unlink()
        size, digest = sha256_stream_copy(source, part)
        if size != int(record["size_bytes"]) or digest != record["sha256"]:
            part.unlink(missing_ok=True)
            raise BackupError("backup_file_changed_during_restore")
        os.replace(part, target)
        _record_copied(work, state, asset_id)
        copied.add(asset_id)
    part_root = work / ".parts"
    if part_root.exists() and not any(part_root.iterdir()):
        part_root.rmdir()
    elif part_root.exists():
        raise BackupError("restore_temporary_files_remain")


def _assert_source_set_unchanged(
    assets: tuple[AssetCandidate, ...], plan: list[dict[str, Any]]
) -> None:
    by_id = {str(item["asset_id"]): item for item in plan}
    for asset in assets:
        record = by_id[asset.asset_id]
        current = _stat_signature(asset.source_path)
        size, digest = sha256_file(asset.source_path)
        if (
            current["size_bytes"] != int(record["size_bytes"])
            or current["mtime_ns"] != int(record["source_mtime_ns"])
            or current["inode"] != int(record["source_inode"])
            or size != int(record["size_bytes"])
            or digest != record["sha256"]
        ):
            raise BackupError("source_changed_after_copy")
    for database in (asset for asset in assets if asset.kind.endswith("database")):
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(f"{database.source_path}{suffix}")
            existed = any(item.source_path == sidecar for item in assets)
            if sidecar.exists() != existed:
                raise BackupError("sqlite_sidecar_set_changed")


def _validated_copied_set(work: Path, state: dict[str, Any]) -> set[str]:
    expected = {str(item["asset_id"]) for item in state.get("expected_assets", [])}
    copied = state.get("copied_asset_ids", [])
    if not isinstance(copied, list) or any(
        str(item) not in expected for item in copied
    ):
        raise BackupError("operation_state_invalid")
    return {str(item) for item in copied}


def _load_operation_state(
    work: Path, operation_kind: str, operation_id: str
) -> dict[str, Any]:
    _ensure_operation_path(work)
    state = load_json(work / "operation-state.json")
    if (
        state.get("operation_kind") != operation_kind
        or state.get("backup_set_id") != operation_id
    ):
        raise BackupError("operation_state_identity_mismatch")
    return state


def _record_copied(work: Path, state: dict[str, Any], asset_id: str) -> None:
    copied = {str(value) for value in state.get("copied_asset_ids", [])}
    copied.add(asset_id)
    state["copied_asset_ids"] = sorted(copied)
    state["updated_at_utc"] = utc_now()
    atomic_write_json(work / "operation-state.json", state)


def _matches(path: Path, record: dict[str, Any]) -> bool:
    if not is_regular_file(path):
        return False
    size, digest = sha256_file(path)
    return size == int(record["size_bytes"]) and digest == record["sha256"]


def _stat_signature(path: Path) -> dict[str, int]:
    if path.is_symlink() or not is_regular_file(path):
        raise BackupError("source_asset_changed_or_linked")
    try:
        value = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise BackupError("source_asset_stat_failed") from exc
    return {
        "size_bytes": value.st_size,
        "mtime_ns": value.st_mtime_ns,
        "inode": int(getattr(value, "st_ino", 0)),
    }


def _ensure_operation_path(path: Path) -> None:
    current = path
    while True:
        if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
            raise BackupError("operation_path_invalid")
        if current.exists() and not current.is_dir():
            raise BackupError("operation_path_invalid")
        if current.parent == current:
            return
        current = current.parent


def _publish_directory(work: Path, final: Path) -> None:
    if final.exists():
        raise BackupError("destination_already_exists")
    try:
        os.rename(work, final)
    except OSError as exc:
        raise BackupError("atomic_publish_failed") from exc


def _normalize_uuid(value: str) -> str:
    try:
        normalized = str(uuid.UUID(value))
    except (ValueError, AttributeError) as exc:
        raise BackupError("backup_set_id_invalid") from exc
    if normalized != value.lower():
        raise BackupError("backup_set_id_invalid")
    return normalized


def _error_code(exc: Exception) -> str:
    return exc.code if isinstance(exc, BackupError) else "unexpected_error"
