from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

from novel_core.phase6_backup.models import (
    ALIAS_PATTERN,
    MANIFEST_VERSION,
    ROOT_ROLES,
    AssetCandidate,
    BackupError,
    DatabaseCandidate,
    SourceRoot,
    dump_redacted_report,
    ensure_safe_child,
    is_regular_file,
    parse_utc,
    safe_relative_path,
    sha256_file,
)
from novel_core.phase6_backup.sqlite_inspection import (
    inspect_database,
    inspect_project_metadata,
    inspect_registry_resolution,
)


def _verify_files(root: Path, files: list[dict[str, Any]]) -> dict[str, Any]:
    failures = 0
    total_bytes = 0
    seen_paths: set[str] = set()
    for record in files:
        relative = safe_relative_path(record.get("backup_relative_path"))
        if relative in seen_paths:
            raise BackupError("duplicate_manifest_destination_path")
        seen_paths.add(relative)
        target = ensure_safe_child(root, relative)
        if not is_regular_file(target):
            failures += 1
            continue
        size, digest = sha256_file(target)
        total_bytes += size
        if size != int(record.get("size_bytes", -1)) or digest != record.get("sha256"):
            failures += 1
    return {
        "status": "ok" if failures == 0 else "failed",
        "file_count": len(files),
        "bytes_checked": total_bytes,
        "failure_count": failures,
    }


def _verify_database_records(
    root: Path,
    files: list[dict[str, Any]],
    expected_databases: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    file_by_id = {str(item["asset_id"]): item for item in files}
    results: list[dict[str, Any]] = []
    for expected in expected_databases:
        database_file = file_by_id.get(str(expected.get("asset_id")))
        if database_file is None:
            raise BackupError("manifest_database_missing_file")
        path = ensure_safe_child(root, str(database_file["backup_relative_path"]))
        actual = inspect_database(path)
        if actual != expected.get("inspection"):
            results.append({**expected, "inspection": actual, "manifest_match": False})
        else:
            results.append({**expected, "manifest_match": True})
    return results


def _registry_resolution(
    manifest: dict[str, Any], database_records: list[dict[str, Any]]
) -> dict[str, Any]:
    registry_files = [
        item for item in database_records if item.get("source_root_role") == "registry"
    ]
    if not registry_files:
        return {
            "status": "not_present",
            "archive_links": {"count": 0, "resolved_count": 0, "unresolved_count": 0},
            "novel_links": {"count": 0, "resolved_count": 0, "unresolved_count": 0},
        }
    if len(registry_files) != 1:
        return {"status": "invalid_registry_count"}
    archives = [
        {
            "workspace_path": _normalized_path(
                str(item.get("workspace_source_path", ""))
            ),
            "project_uuids": item.get("inspection", {}).get(
                "archive_project_uuids", []
            ),
        }
        for item in database_records
        if item.get("source_root_role") in {"archive", "isolated_archive"}
    ]
    novel_slugs = {
        str(item.get("identity", {}).get("novel_slug"))
        for item in database_records
        if item.get("source_root_role") == "novel"
        and item.get("identity", {}).get("novel_slug")
    }
    registry_data = registry_files[0].get("inspection", {}).get("registry_data", {})
    result = inspect_registry_resolution(
        registry_data, archives=archives, novel_slugs=novel_slugs
    )
    return result


def _check_raw_references(
    databases: list[dict[str, Any]], files: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    raw_by_workspace: dict[str, list[dict[str, Any]]] = {}
    for item in files:
        if item.get("kind") == "raw_artifact":
            raw_by_workspace.setdefault(str(item.get("workspace_key")), []).append(item)
    for database in databases:
        raw_info = database.get("inspection", {}).get("raw_artifacts", {})
        status = raw_info.get("status")
        if status == "not_applicable":
            continue
        if status != "ok":
            result.append(
                {
                    "database_asset_id": database.get("asset_id"),
                    "status": "unsupported_schema",
                    "reference_count": 0,
                }
            )
            continue
        candidates = raw_by_workspace.get(str(database.get("workspace_key")), [])
        for reference in raw_info.get("references", []):
            if reference.get("status") == "invalid_digest":
                result.append(
                    {
                        "database_asset_id": database.get("asset_id"),
                        "status": "invalid_digest",
                    }
                )
                continue
            digest = str(reference.get("sha256"))
            expected_size = int(reference.get("size_bytes", -1))
            matching = [
                item
                for item in candidates
                if item.get("sha256") == digest
                and int(item.get("size_bytes", -2)) == expected_size
            ]
            mismatch = [
                item
                for item in candidates
                if _raw_path_matches(reference.get("relative_path"), item, database)
                or Path(str(item.get("source_relative_path", ""))).name.startswith(
                    digest
                )
            ]
            if reference.get("relative_path") is not None:
                matches_path = [
                    item
                    for item in candidates
                    if _raw_path_matches(reference.get("relative_path"), item, database)
                ]
                selected = matches_path
            else:
                selected = matching
            if selected and all(
                item.get("sha256") == digest
                and int(item.get("size_bytes", -2)) == expected_size
                for item in selected
            ):
                check_status = "ok"
            elif mismatch:
                check_status = "hash_or_size_mismatch"
            else:
                check_status = "missing"
            result.append(
                {
                    "database_asset_id": database.get("asset_id"),
                    "sha256": digest,
                    "expected_size_bytes": expected_size,
                    "matched_asset_ids": [item["asset_id"] for item in selected],
                    "status": check_status,
                }
            )
    return result


def _raw_path_matches(
    relative_path: object, asset: dict[str, Any], database: dict[str, Any]
) -> bool:
    if not isinstance(relative_path, str):
        return False
    try:
        expected = safe_relative_path(relative_path)
        workspace_relative = str(database.get("workspace_source_relative_path", ""))
        source_relative = safe_relative_path(
            f"{workspace_relative}/{expected}" if workspace_relative else expected
        )
    except BackupError:
        return False
    return asset.get("source_relative_path") == source_relative


def _sidecar_records(
    database: DatabaseCandidate,
    assets: tuple[AssetCandidate, ...],
    plan_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for suffix in ("-wal", "-shm", "-journal"):
        path = Path(f"{database.source_path}{suffix}")
        asset = next((item for item in assets if item.source_path == path), None)
        result.append(
            {
                "suffix": suffix,
                "present": asset is not None,
                "size_bytes": 0
                if asset is None
                else int(plan_by_id[asset.asset_id]["size_bytes"]),
                "sha256": None
                if asset is None
                else str(plan_by_id[asset.asset_id]["sha256"]),
                "handling": "absent_at_inventory"
                if asset is None
                else "copied_as_manifest_file",
            }
        )
    return result


def _project_metadata_check(databases: list[dict[str, Any]]) -> dict[str, Any]:
    relevant = [item for item in databases if item.get("source_root_role") == "novel"]
    failures = sum(
        1
        for item in relevant
        if item.get("identity", {}).get("metadata_status")
        in {"invalid", "project_id_mismatch"}
    )
    return {
        "status": "ok" if failures == 0 else "failed",
        "database_count": len(relevant),
        "failure_count": failures,
    }


def _add_archive_lineage(
    databases: list[dict[str, Any]], raw_checks: list[dict[str, Any]]
) -> None:
    by_database: dict[str, list[dict[str, Any]]] = {}
    for item in raw_checks:
        by_database.setdefault(str(item.get("database_asset_id")), []).append(item)
    archive_databases = [
        item
        for item in databases
        if item.get("source_root_role") in {"archive", "isolated_archive"}
    ]
    counts: dict[str, int] = {}
    for item in archive_databases:
        for project_uuid in item.get("inspection", {}).get("archive_project_uuids", []):
            counts[str(project_uuid)] = counts.get(str(project_uuid), 0) + 1
    for item in archive_databases:
        identity = item.setdefault("identity", {})
        references = by_database.get(str(item.get("asset_id")), [])
        identity["raw_reference_status"] = (
            "not_applicable"
            if not references
            else "ok"
            if all(reference.get("status") == "ok" for reference in references)
            else "incomplete"
        )
        duplicate_count = max(
            (
                counts.get(str(project_uuid), 0)
                for project_uuid in item.get("inspection", {}).get(
                    "archive_project_uuids", []
                )
            ),
            default=0,
        )
        if duplicate_count > 1:
            identity["duplicate_archive_uuid_group_size"] = duplicate_count
            identity["activation_policy"] = "preserve_and_resolve_explicitly"
            identity["active_dataset_eligible"] = False


def _project_metadata_check_at_root(
    root: Path,
    databases: list[dict[str, Any]],
    files: list[dict[str, Any]],
) -> dict[str, Any]:
    failures = 0
    checked = 0
    for database in databases:
        if database.get("source_root_role") != "novel":
            continue
        expected = database.get("identity", {})
        slug = expected.get("novel_slug")
        if not slug:
            continue
        checked += 1
        expected_relative = str(database.get("workspace_source_relative_path", ""))
        metadata_relative = (
            f"{expected_relative}/project.json" if expected_relative else "project.json"
        )
        metadata_record = next(
            (
                item
                for item in files
                if item.get("kind") == "project_metadata"
                and item.get("source_root_alias") == database.get("source_root_alias")
                and item.get("source_relative_path") == metadata_relative
            ),
            None,
        )
        if expected.get("metadata_status") == "missing":
            if metadata_record is not None:
                failures += 1
            continue
        if metadata_record is None:
            failures += 1
            continue
        metadata_path = ensure_safe_child(
            root, str(metadata_record.get("backup_relative_path", ""))
        )
        actual = inspect_project_metadata(
            metadata_path.parent, directory_slug=str(slug)
        )
        if actual != expected:
            failures += 1
    return {
        "status": "ok" if failures == 0 else "failed",
        "database_count": checked,
        "failure_count": failures,
    }


def _manifest_report(manifest: dict[str, Any]) -> dict[str, Any]:
    return dump_redacted_report(
        status=str(manifest["status"]),
        backup_set_id=str(manifest["backup_set_id"]),
        file_count=len(manifest["files"]),
        database_count=len(manifest["databases"]),
        bytes_total=sum(int(item["size_bytes"]) for item in manifest["files"]),
        checks=manifest["checks"],
    )


def _validate_manifest_header(manifest: dict[str, Any]) -> None:
    if manifest.get("manifest_version") != MANIFEST_VERSION:
        raise BackupError("unsupported_manifest_version")
    if manifest.get("status") not in {"complete", "partial"}:
        raise BackupError("manifest_status_invalid")
    if not parse_utc(manifest.get("created_at_utc")) or not parse_utc(
        manifest.get("completed_at_utc")
    ):
        raise BackupError("manifest_timestamp_invalid")
    _normalize_manifest_uuid(str(manifest.get("backup_set_id", "")))
    if not isinstance(manifest.get("source_roots"), list):
        raise BackupError("manifest_source_roots_invalid")
    consistency = manifest.get("consistency")
    if (
        not isinstance(consistency, dict)
        or consistency.get("mode") != "offline_writer_quiescence_attested"
        or consistency.get("writer_quiescence_attested") is not True
        or not isinstance(consistency.get("quiescence_evidence_sha256"), str)
        or len(consistency["quiescence_evidence_sha256"]) != 64
    ):
        raise BackupError("manifest_consistency_boundary_invalid")
    aliases: set[str] = set()
    for root in manifest["source_roots"]:
        if (
            not isinstance(root, dict)
            or root.get("role") not in ROOT_ROLES
            or not isinstance(root.get("alias"), str)
            or ALIAS_PATTERN.fullmatch(root["alias"]) is None
            or not isinstance(root.get("selected_path"), str)
        ):
            raise BackupError("manifest_source_roots_invalid")
        if root["alias"] in aliases:
            raise BackupError("manifest_source_roots_invalid")
        aliases.add(root["alias"])


def _roots_from_manifest(manifest: dict[str, Any]) -> tuple[SourceRoot, ...]:
    roots: list[SourceRoot] = []
    for item in manifest.get("source_roots", []):
        if not isinstance(item, dict):
            raise BackupError("manifest_source_roots_invalid")
        root = SourceRoot(
            role=str(item.get("role", "")),
            alias=str(item.get("alias", "")),
            path=Path(str(item.get("selected_path", ""))),
        )
        if root.role not in ROOT_ROLES or ALIAS_PATTERN.fullmatch(root.alias) is None:
            raise BackupError("manifest_source_roots_invalid")
        roots.append(root)
    return tuple(roots)


def _root_records(roots: tuple[SourceRoot, ...]) -> list[dict[str, str]]:
    return [
        {"role": root.role, "alias": root.alias, "selected_path": str(root.path)}
        for root in roots
    ]


def _same_roots(records: object, roots: tuple[SourceRoot, ...]) -> bool:
    if not isinstance(records, list):
        return False
    return records == _root_records(roots)


def _workspace_relative(
    database: DatabaseCandidate, roots: tuple[SourceRoot, ...]
) -> str:
    root = next(item for item in roots if item.alias == database.root_alias)
    base = root.path.parent if root.path.is_file() else root.path
    if root.path.is_file() and database.workspace_source_path == base:
        return "registry-root"
    try:
        relative = database.workspace_source_path.relative_to(base).as_posix()
        return "" if relative == "." else relative
    except ValueError as exc:
        raise BackupError("workspace_path_outside_source_root") from exc


def _restore_plan(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in files:
        asset_id = str(item.get("asset_id", ""))
        relative = safe_relative_path(item.get("backup_relative_path"))
        digest = item.get("sha256")
        size = item.get("size_bytes")
        if (
            not asset_id
            or asset_id in seen
            or not isinstance(size, int)
            or size < 0
            or not isinstance(digest, str)
            or len(digest) != 64
        ):
            raise BackupError("manifest_file_record_invalid")
        seen.add(asset_id)
        result.append(
            {
                "asset_id": asset_id,
                "backup_relative_path": relative,
                "size_bytes": size,
                "sha256": digest,
            }
        )
    return result


def _verify_stage_files(root: Path, files: list[dict[str, Any]]) -> dict[str, Any]:
    return _verify_files(root, files)


def _checks_from_database_results(
    databases: list[dict[str, Any]], registry_result: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    checks: dict[str, dict[str, Any]] = {
        "sqlite_integrity": {"status": "ok", "failure_count": 0},
        "foreign_key": {"status": "ok", "failure_count": 0},
        "schema_migration_ledger": {"status": "ok", "failure_count": 0},
        "draft_lineage": {"status": "ok", "failure_count": 0},
        "manifest_database_match": {"status": "ok", "failure_count": 0},
        "registry_identity_resolution": {
            "status": "ok"
            if registry_result.get("status") in {"ok", "not_present"}
            else "failed",
            "registry_status": registry_result.get("status"),
        },
    }
    for database in databases:
        inspection = database.get("inspection", {})
        if inspection.get("integrity_check", {}).get("status") != "ok":
            _increment_failure(checks["sqlite_integrity"])
        if inspection.get("foreign_key_check", {}).get("status") != "ok":
            _increment_failure(checks["foreign_key"])
        if inspection.get("schema_migrations", {}).get("status") not in {
            "ok",
            "absent",
        }:
            _increment_failure(checks["schema_migration_ledger"])
        if inspection.get("draft_lineage", {}).get("status") not in {
            "ok",
            "not_applicable",
        }:
            _increment_failure(checks["draft_lineage"])
        if database.get("manifest_match") is False:
            _increment_failure(checks["manifest_database_match"])
    return checks


def _increment_failure(check: dict[str, Any]) -> None:
    check["status"] = "failed"
    check["failure_count"] = int(check.get("failure_count", 0)) + 1


def _summary_check(records: list[dict[str, Any]]) -> dict[str, Any]:
    failures = sum(1 for item in records if item.get("status") != "ok")
    return {
        "status": "ok" if failures == 0 else "failed",
        "reference_count": len(records),
        "failure_count": failures,
    }


def _unexpected_files(root: Path, files: list[dict[str, Any]]) -> int:
    expected = {safe_relative_path(item.get("backup_relative_path")) for item in files}
    expected.update({"manifest.json", "report.json"})
    actual: set[str] = set()
    for current, directory_names, file_names in os.walk(root, followlinks=False):
        current_path = Path(current)
        directory_names.sort()
        file_names.sort()
        if any(
            (current_path / name).is_symlink() for name in directory_names + file_names
        ):
            raise BackupError("backup_tree_contains_link")
        for name in file_names:
            actual.add((current_path / name).relative_to(root).as_posix())
    return len(actual - expected)


def _normalize_manifest_uuid(value: str) -> str:
    try:
        normalized = str(uuid.UUID(value))
    except (ValueError, AttributeError) as exc:
        raise BackupError("backup_set_id_invalid") from exc
    if normalized != value.lower():
        raise BackupError("backup_set_id_invalid")
    return normalized


def _normalized_path(value: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(value)))
