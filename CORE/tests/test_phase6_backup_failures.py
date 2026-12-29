from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest
from _phase6_backup_support import make_evidence, make_fixture

from novel_core.phase6_backup import (
    BackupError,
    backup_set,
    restore_stage,
    verify_backup,
)
from novel_core.phase6_backup.models import (
    SourceRoot,
    safe_relative_path,
    validate_destination,
)


def test_foreign_key_mismatch_and_draft_gap_make_backup_partial(tmp_path: Path) -> None:
    fixture = make_fixture(
        tmp_path,
        invalid_draft_chain=True,
        foreign_key_mismatch=True,
    )
    result = backup_set(
        roots=fixture.roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(fixture.roots),
    )
    manifest = json.loads((result.path / "manifest.json").read_text(encoding="utf-8"))
    assert result.status == "partial"
    assert manifest["checks"]["foreign_key"]["status"] == "failed"
    assert manifest["checks"]["draft_lineage"]["status"] == "failed"
    assert verify_backup(result.path)["status"] == "partial"
    with pytest.raises(BackupError, match="backup_set_not_complete"):
        restore_stage(
            backup_path=result.path,
            stage_path=tmp_path / "stage" / "failed-stage",
        )
    assert not (tmp_path / "stage" / "failed-stage").exists()


def test_raw_hash_mismatch_is_partial_and_tampered_backup_is_detected(
    tmp_path: Path,
) -> None:
    fixture = make_fixture(tmp_path, tamper_raw=True)
    result = backup_set(
        roots=fixture.roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(fixture.roots),
    )
    manifest = json.loads((result.path / "manifest.json").read_text(encoding="utf-8"))
    assert result.status == "partial"
    assert any(
        item["status"] == "hash_or_size_mismatch"
        for item in manifest["raw_artifact_checks"]
    )

    valid_fixture = make_fixture(tmp_path / "valid")
    valid_result = backup_set(
        roots=valid_fixture.roots,
        destination_root=tmp_path / "valid-backup",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(valid_fixture.roots),
    )
    backup_manifest = json.loads(
        (valid_result.path / "manifest.json").read_text(encoding="utf-8")
    )
    raw_asset = next(
        item for item in backup_manifest["files"] if item["kind"] == "raw_artifact"
    )
    target = valid_result.path.joinpath(*Path(raw_asset["backup_relative_path"]).parts)
    target.write_bytes(b"corrupt")
    assert verify_backup(valid_result.path)["status"] == "partial"
    with pytest.raises(BackupError, match="backup_set_not_complete"):
        restore_stage(
            backup_path=valid_result.path,
            stage_path=tmp_path / "valid-stage" / "restore",
        )


def test_sidecar_cohort_is_copied_and_recorded(tmp_path: Path) -> None:
    root = tmp_path / "archive-source"
    workspace = root / "one"
    workspace.mkdir(parents=True)
    raw = workspace / "raw"
    raw.mkdir()
    path = workspace / "archive.sqlite3"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA wal_autocheckpoint=0")
    connection.execute("CREATE TABLE projects(id TEXT PRIMARY KEY)")
    connection.execute("INSERT INTO projects VALUES ('fixture')")
    connection.commit()
    wal_path = Path(f"{path}-wal")
    assert wal_path.exists()
    roots = (SourceRoot("archive", "archive", root),)
    try:
        result = backup_set(
            roots=roots,
            destination_root=tmp_path / "backup-sets",
            backup_set_id=str(uuid4()),
            evidence=make_evidence(roots),
        )
        manifest = json.loads(
            (result.path / "manifest.json").read_text(encoding="utf-8")
        )
        database = manifest["databases"][0]
        wal = next(item for item in database["sidecars"] if item["suffix"] == "-wal")
        assert wal["present"] is True
        assert wal["handling"] == "copied_as_manifest_file"
        assert wal["size_bytes"] > 0
        assert any(
            item["kind"] == "sqlite_sidecar"
            and item["source_relative_path"].endswith("-wal")
            for item in manifest["files"]
        )
    finally:
        connection.close()


def test_existing_destination_is_never_overwritten(tmp_path: Path) -> None:
    fixture = make_fixture(tmp_path)
    destination_root = tmp_path / "backup-sets"
    destination_root.mkdir()
    selected_id = str(uuid4())
    destination = destination_root / selected_id
    destination.mkdir()
    sentinel = destination / "user-file.txt"
    sentinel.write_text("keep", encoding="utf-8")

    with pytest.raises(BackupError):
        backup_set(
            roots=fixture.roots,
            destination_root=destination_root,
            backup_set_id=selected_id,
            evidence=make_evidence(fixture.roots),
        )
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_path_traversal_and_symlink_source_fail_closed(tmp_path: Path) -> None:
    for value in ("../escape", "/absolute", "C:/drive", "roots\\alias\\file"):
        with pytest.raises(BackupError, match="unsafe_relative_path"):
            safe_relative_path(value)

    source = tmp_path / "source"
    target = tmp_path / "outside"
    source.mkdir()
    target.mkdir()
    (target / "archive.sqlite3").write_bytes(b"fixture")
    linked = source / "linked"
    try:
        linked.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable on this Windows host")
    roots = (SourceRoot("archive", "linked", source),)
    with pytest.raises(BackupError, match="source_tree_contains_link"):
        backup_set(
            roots=roots,
            destination_root=tmp_path / "backup-sets",
            backup_set_id=str(uuid4()),
            evidence=make_evidence(roots),
        )


def test_linked_destination_and_backup_paths_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import novel_core.phase6_backup.models as models

    linked = tmp_path / "linked-path"
    original_is_symlink = Path.is_symlink

    def is_symlink(path: Path) -> bool:
        return path == linked or original_is_symlink(path)

    monkeypatch.setattr(Path, "is_symlink", is_symlink)
    with pytest.raises(BackupError, match="destination_is_link"):
        validate_destination(linked, ())
    with pytest.raises(BackupError, match="path_contains_link"):
        models.ensure_no_links(linked)
    with pytest.raises(BackupError, match="path_contains_link"):
        verify_backup(linked)
    with pytest.raises(BackupError, match="path_contains_link"):
        restore_stage(backup_path=linked, stage_path=tmp_path / "stage")


def test_invalid_quiescence_evidence_is_rejected_without_copy(tmp_path: Path) -> None:
    fixture = make_fixture(tmp_path)
    evidence = make_evidence(fixture.roots)
    evidence["verification_method"] = "listener_absence_only"
    with pytest.raises(BackupError, match="quiescence_evidence_invalid"):
        backup_set(
            roots=fixture.roots,
            destination_root=tmp_path / "backup-sets",
            backup_set_id=str(uuid4()),
            evidence=evidence,
        )
    assert not (tmp_path / "backup-sets").exists()
