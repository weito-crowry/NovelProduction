from __future__ import annotations

from pathlib import Path
from typing import Any

from novel_core.phase6_backup.manifest_support import (
    _add_archive_lineage,
    _check_raw_references,
    _checks_from_database_results,
    _project_metadata_check,
    _registry_resolution,
    _root_records,
    _sidecar_records,
    _summary_check,
    _workspace_relative,
)
from novel_core.phase6_backup.models import (
    GENERATOR_VERSION,
    MANIFEST_VERSION,
    Inventory,
    ensure_safe_child,
    quiescence_evidence_sha256,
    utc_now,
)
from novel_core.phase6_backup.sqlite_inspection import (
    inspect_database,
    inspect_project_metadata,
)


def _build_manifest(
    *,
    backup_set_id: str,
    inventory: Inventory,
    plan: list[dict[str, Any]],
    evidence: dict[str, Any],
    backup_root: Path,
    started_at_utc: str,
) -> dict[str, Any]:
    plan_by_id = {str(item["asset_id"]): item for item in plan}
    file_records: list[dict[str, Any]] = []
    for asset in inventory.assets:
        item = plan_by_id[asset.asset_id]
        file_records.append(
            {
                "asset_id": asset.asset_id,
                "source_root_role": asset.root_role,
                "source_root_alias": asset.root_alias,
                "source_relative_path": asset.source_relative_path,
                "backup_relative_path": asset.backup_relative_path,
                "kind": asset.kind,
                "workspace_key": asset.workspace_key,
                "size_bytes": int(item["size_bytes"]),
                "sha256": str(item["sha256"]),
            }
        )

    database_records: list[dict[str, Any]] = []
    for database in inventory.databases:
        target = ensure_safe_child(backup_root, database.backup_relative_path)
        inspection = inspect_database(target)
        if database.root_role == "novel":
            identity = inspect_project_metadata(
                target.parent, directory_slug=database.workspace_source_path.name
            )
        elif database.root_role in {"archive", "isolated_archive"}:
            identity = {
                "archive_project_uuids": inspection["archive_project_uuids"],
                "logical_origin": (
                    "isolated_legacy_archive_copy"
                    if database.root_role == "isolated_archive"
                    else "legacy_archive_workspace"
                ),
            }
            if database.root_role == "isolated_archive":
                identity["active_dataset_eligible"] = False
        elif database.root_role == "registry":
            identity = {"logical_origin": "integrated_registry"}
        else:
            identity = {"logical_origin": "internal_archive_store"}
        sidecars = _sidecar_records(database, inventory.assets, plan_by_id)
        database_records.append(
            {
                "asset_id": database.asset_id,
                "source_root_role": database.root_role,
                "source_root_alias": database.root_alias,
                "source_relative_path": database.source_relative_path,
                "backup_relative_path": database.backup_relative_path,
                "workspace_key": database.workspace_key,
                "workspace_source_path": str(database.workspace_source_path),
                "workspace_source_relative_path": _workspace_relative(
                    database, inventory.roots
                ),
                "identity": identity,
                "sidecars": sidecars,
                "inspection": inspection,
            }
        )

    raw_checks = _check_raw_references(database_records, file_records)
    _add_archive_lineage(database_records, raw_checks)
    registry_resolution = _registry_resolution(
        {"databases": database_records}, database_records
    )
    checks = _checks_from_database_results(database_records, registry_resolution)
    checks["raw_artifacts"] = _summary_check(raw_checks)
    checks["project_metadata"] = _project_metadata_check(database_records)
    status = (
        "complete"
        if all(value["status"] == "ok" for value in checks.values())
        else "partial"
    )
    completed_at = utc_now()
    return {
        "manifest_version": MANIFEST_VERSION,
        "backup_set_id": backup_set_id,
        "status": status,
        "valid": status == "complete",
        "created_at_utc": started_at_utc,
        "completed_at_utc": completed_at,
        "generator": {
            "name": "novel-production-phase6-backup",
            "version": GENERATOR_VERSION,
        },
        "consistency": {
            "mode": "offline_writer_quiescence_attested",
            "boundary_started_at_utc": evidence["checked_at_utc"],
            "boundary_ended_at_utc": completed_at,
            "root_aliases": sorted(root.alias for root in inventory.roots),
            "quiescence_evidence_sha256": quiescence_evidence_sha256(evidence),
            "verification_method": evidence["verification_method"],
            "writer_quiescence_attested": True,
            "external_writer_race_exclusion": "not_provable_by_file_checks_alone",
            "sqlite_sidecars": "observed_and_copied_as_separate_files_when_present",
        },
        "source_roots": _root_records(inventory.roots),
        "files": file_records,
        "databases": database_records,
        "raw_artifact_checks": raw_checks,
        "registry_resolution": registry_resolution,
        "checks": checks,
    }
