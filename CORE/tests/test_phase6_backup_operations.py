from __future__ import annotations

import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from uuid import uuid4

from _phase6_backup_support import (
    make_evidence,
    make_fixture,
    migration_005_entry,
    snapshot_hashes,
)

from novel_core.phase6_backup import (
    BackupError,
    backup_set,
    restore_stage,
    verify_backup,
)
from novel_core.phase6_backup.cli import main
from novel_core.phase6_backup.models import SourceRoot


def test_backup_and_stage_restore_preserve_fixture_and_are_idempotent(
    tmp_path: Path,
) -> None:
    fixture = make_fixture(tmp_path)
    watched = (
        *fixture.archive_paths,
        *fixture.raw_paths,
        fixture.registry_path,
        fixture.story_path,
        fixture.project_metadata_path,
    )
    source_hashes = snapshot_hashes(tuple(watched))
    migration_before = migration_005_entry(fixture.story_path)
    selected_id = str(uuid4())

    result = backup_set(
        roots=fixture.roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=selected_id,
        evidence=make_evidence(fixture.roots),
    )

    assert result.status == "complete"
    manifest = json.loads((result.path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 1
    assert manifest["backup_set_id"] == selected_id
    assert manifest["checks"]["registry_identity_resolution"]["status"] == "ok"
    assert manifest["registry_resolution"]["archive_links"]["resolved_count"] == 2
    assert manifest["registry_resolution"]["novel_links"]["resolved_count"] == 1
    assert manifest["checks"]["raw_artifacts"]["reference_count"] == 2
    assert manifest["checks"]["draft_lineage"]["status"] == "ok"
    story_record = next(
        item for item in manifest["databases"] if item["source_root_role"] == "novel"
    )
    assert story_record["inspection"]["draft_lineage"]["row_count"] == 2
    assert story_record["inspection"]["migration_005"] == {
        "status": "applied",
        "checksum": fixture.migration_005_checksum,
    }
    assert all(
        sidecar["handling"] == "absent_at_inventory"
        for record in manifest["databases"]
        for sidecar in record["sidecars"]
    )
    public_report = (result.path / "report.json").read_text(encoding="utf-8")
    assert str(fixture.story_path.parent) not in public_report
    assert fixture.project_slug not in public_report

    verification = verify_backup(result.path)
    assert verification["status"] == "complete"
    stage = tmp_path / "isolated-stage" / f"restore-{selected_id}"
    restored = restore_stage(backup_path=result.path, stage_path=stage)
    assert restored.status == "complete"
    assert stage.is_dir()
    assert (
        json.loads((stage / "restore-report.json").read_text(encoding="utf-8"))[
            "status"
        ]
        == "complete"
    )

    repeated_backup = backup_set(
        roots=fixture.roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=selected_id,
        evidence=make_evidence(fixture.roots),
    )
    repeated_restore = restore_stage(backup_path=result.path, stage_path=stage)
    assert repeated_backup.reused_existing
    assert repeated_restore.reused_existing
    assert snapshot_hashes(tuple(watched)) == source_hashes
    assert migration_005_entry(fixture.story_path) == migration_before


def test_missing_duplicate_archive_copy_is_preserved_as_partial_and_never_activated(
    tmp_path: Path,
) -> None:
    configured_root = tmp_path / "archive-source"
    active_workspace = configured_root / "A05"
    isolated_workspace = active_workspace / "deep" / "A06"
    active_workspace.mkdir(parents=True)
    isolated_workspace.mkdir(parents=True)
    duplicate_id = "aaarchive-fixture-project"
    digest = "a" * 64
    active_raw = active_workspace / "raw"
    active_raw.mkdir()
    active_raw.joinpath(f"{digest}.bin").write_bytes(b"fixture raw")
    isolated_raw = isolated_workspace / "raw"
    isolated_raw.mkdir()
    _minimal_archive(active_workspace / "archive.sqlite3", duplicate_id, digest, 11)
    _minimal_archive(isolated_workspace / "archive.sqlite3", duplicate_id, digest, 11)

    roots = (
        SourceRoot("archive", "configured", configured_root),
        SourceRoot("isolated_archive", "A06", isolated_workspace),
    )
    isolated_id = str(uuid4())
    isolated_result = backup_set(
        roots=roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=isolated_id,
        evidence=make_evidence(roots),
    )
    isolated_manifest = json.loads(
        (isolated_result.path / "manifest.json").read_text(encoding="utf-8")
    )
    assert isolated_result.status == "partial"
    active_record = next(
        item
        for item in isolated_manifest["databases"]
        if item["source_root_role"] == "archive"
    )
    isolated_record = next(
        item
        for item in isolated_manifest["databases"]
        if item["source_root_role"] == "isolated_archive"
    )
    assert len(isolated_manifest["databases"]) == 2
    assert active_record["identity"]["duplicate_archive_uuid_group_size"] == 2
    assert isolated_record["identity"]["active_dataset_eligible"] is False
    assert isolated_record["identity"]["raw_reference_status"] == "incomplete"
    assert (
        isolated_record["identity"]["activation_policy"]
        == "preserve_and_resolve_explicitly"
    )
    assert any(
        item["status"] == "missing" for item in isolated_manifest["raw_artifact_checks"]
    )
    try:
        restore_stage(
            backup_path=isolated_result.path,
            stage_path=tmp_path / "stage" / f"restore-{isolated_id}",
        )
    except BackupError as exc:
        assert exc.code == "backup_set_not_complete"
    else:
        raise AssertionError("partial backup must not be restored")


def test_cli_fixture_dogfood_inventory_backup_verify_and_restore(
    tmp_path: Path,
) -> None:
    fixture = make_fixture(tmp_path)
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(json.dumps(make_evidence(fixture.roots)), encoding="utf-8")
    destination = tmp_path / "backup-sets"
    selected_id = str(uuid4())

    def root_args() -> list[str]:
        values: list[str] = []
        for root in fixture.roots:
            values.extend(["--root", f"{root.role}:{root.alias}={root.path}"])
        return values

    def run(arguments: list[str]) -> dict[str, object]:
        output = StringIO()
        with redirect_stdout(output):
            assert main(arguments) == 0
        return json.loads(output.getvalue())

    inventory = run(["inventory", *root_args()])
    assert inventory["status"] == "inventory_only"
    dry_run = run(
        [
            "backup",
            *root_args(),
            "--destination-root",
            str(destination),
            "--dry-run",
        ]
    )
    assert dry_run["status"] == "dry_run"
    assert not destination.exists()

    backup_report = run(
        [
            "backup",
            *root_args(),
            "--destination-root",
            str(destination),
            "--backup-set-id",
            selected_id,
            "--quiescence-evidence",
            str(evidence_path),
        ]
    )
    assert backup_report["status"] == "complete"
    backup_path = destination / selected_id
    assert run(["verify", "--backup", str(backup_path)])["status"] == "complete"
    stage_path = tmp_path / "stages" / "fixture-stage"
    restore_report = run(
        ["restore", "--backup", str(backup_path), "--stage", str(stage_path)]
    )
    assert restore_report["status"] == "complete"


def _minimal_archive(path: Path, project_id: str, digest: str, size: int) -> None:
    import sqlite3

    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            "CREATE TABLE projects(id TEXT PRIMARY KEY);"
            "CREATE TABLE raw_artifacts(sha256 TEXT, size_bytes INTEGER, "
            "relative_path TEXT);"
        )
        connection.execute("INSERT INTO projects VALUES (?)", (project_id,))
        connection.execute(
            "INSERT INTO raw_artifacts VALUES (?, ?, ?)",
            (digest, size, f"raw/{digest}.bin"),
        )
        connection.execute("PRAGMA user_version=7")
        connection.commit()
    finally:
        connection.close()
