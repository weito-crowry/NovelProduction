from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from _phase6_backup_support import (
    BackupFixture,
    make_evidence,
    make_fixture,
    snapshot_hashes,
)

from novel_core.phase6_backup import BackupError, backup_set, operations, restore_stage
from novel_core.phase6_backup.models import OperationResult


def _create_stage(tmp_path: Path) -> tuple[OperationResult, Path, BackupFixture]:
    fixture = make_fixture(tmp_path / "fixture")
    backup = backup_set(
        roots=fixture.roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(fixture.roots),
    )
    stage = tmp_path / "stages" / "accepted-stage"
    restored = restore_stage(backup_path=backup.path, stage_path=stage)
    assert restored.status == "complete"
    return backup, stage, fixture


def _snapshot_files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _assert_reuse_rejected_without_changes(
    backup: OperationResult, stage: Path, before: dict[str, bytes]
) -> None:
    with pytest.raises(BackupError, match="existing_stage_verification_failed"):
        restore_stage(backup_path=backup.path, stage_path=stage)
    assert _snapshot_files(stage) == before


def test_valid_existing_stage_is_reused_after_full_validation(tmp_path: Path) -> None:
    backup, stage, _fixture = _create_stage(tmp_path)

    result = restore_stage(backup_path=backup.path, stage_path=stage)

    assert result.status == "complete"
    assert result.reused_existing is True


def test_initial_restore_does_not_publish_work_with_extra_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = make_fixture(tmp_path / "fixture")
    source_paths = (
        *fixture.archive_paths,
        *fixture.raw_paths,
        fixture.registry_path,
        fixture.story_path,
        fixture.project_metadata_path,
    )
    source_hashes = snapshot_hashes(tuple(source_paths))
    backup = backup_set(
        roots=fixture.roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(fixture.roots),
    )
    stage = tmp_path / "stages" / "first-stage"
    original_copy = operations._copy_manifest_files

    def copy_then_add_extra(
        backup_root: Path,
        work_root: Path,
        files: list[dict[str, Any]],
        plan: list[dict[str, Any]],
        copied: set[str],
        state: dict[str, Any],
    ) -> None:
        original_copy(backup_root, work_root, files, plan, copied, state)
        (work_root / "unexpected.bin").write_bytes(b"must not be published")

    monkeypatch.setattr(operations, "_copy_manifest_files", copy_then_add_extra)
    with pytest.raises(BackupError, match="stage_validation_failed"):
        restore_stage(backup_path=backup.path, stage_path=stage)

    work = operations.restore_work_path(stage, backup.backup_set_id)
    assert not stage.exists()
    assert (work / "unexpected.bin").read_bytes() == b"must not be published"
    assert snapshot_hashes(tuple(source_paths)) == source_hashes


def test_extra_stage_file_is_rejected_and_left_untouched(tmp_path: Path) -> None:
    backup, stage, _fixture = _create_stage(tmp_path)
    extra = stage / "unexpected.bin"
    extra.write_bytes(b"keep this user-added file")
    before = _snapshot_files(stage)

    _assert_reuse_rejected_without_changes(backup, stage, before)


@pytest.mark.parametrize("link_kind", ["symlink", "junction"])
def test_stage_links_are_rejected_without_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, link_kind: str
) -> None:
    backup, stage, _fixture = _create_stage(tmp_path)
    linked_path = stage / "linked-extra.bin"
    linked_path.write_bytes(b"retained fixture file")
    before = _snapshot_files(stage)

    if link_kind == "symlink":
        original = Path.is_symlink

        def marked_symlink(path: Path) -> bool:
            return path == linked_path or original(path)

        monkeypatch.setattr(Path, "is_symlink", marked_symlink)
    else:
        original_junction = getattr(Path, "is_junction", None)
        if original_junction is None:
            pytest.skip("Path.is_junction is unavailable on this Python host")

        def marked_junction(path: Path) -> bool:
            return path == linked_path or original_junction(path)

        monkeypatch.setattr(Path, "is_junction", marked_junction)

    _assert_reuse_rejected_without_changes(backup, stage, before)


@pytest.mark.parametrize(
    ("field", "value_factory"),
    [
        ("status", lambda: "partial"),
        ("file_count", lambda: 999),
        ("database_count", lambda: 999),
        ("bytes_total", lambda: 0),
        ("backup_set_id", lambda: str(uuid4())),
    ],
)
def test_restore_report_identity_and_counts_are_verified(
    tmp_path: Path, field: str, value_factory: Callable[[], object]
) -> None:
    backup, stage, _fixture = _create_stage(tmp_path)
    report_path = stage / "restore-report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report[field] = value_factory()
    report_path.write_text(json.dumps(report), encoding="utf-8")
    before = _snapshot_files(stage)

    _assert_reuse_rejected_without_changes(backup, stage, before)


def test_tampered_backup_manifest_evidence_is_rejected_without_repair(
    tmp_path: Path,
) -> None:
    backup, stage, _fixture = _create_stage(tmp_path)
    evidence = stage / "backup-manifest.json"
    evidence.write_bytes(evidence.read_bytes() + b" ")
    before = _snapshot_files(stage)

    _assert_reuse_rejected_without_changes(backup, stage, before)


def test_backup_manifest_change_invalidates_existing_stage_evidence(
    tmp_path: Path,
) -> None:
    backup, stage, _fixture = _create_stage(tmp_path)
    manifest_path = backup.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["generator"]["version"] = "fixture-different-manifest"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    before = _snapshot_files(stage)

    _assert_reuse_rejected_without_changes(backup, stage, before)


def test_another_backup_stage_evidence_is_not_accepted(tmp_path: Path) -> None:
    backup, stage, fixture = _create_stage(tmp_path)
    other_backup = backup_set(
        roots=fixture.roots,
        destination_root=tmp_path / "other-backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(fixture.roots),
    )
    (stage / "backup-manifest.json").write_bytes(
        (other_backup.path / "manifest.json").read_bytes()
    )
    before = _snapshot_files(stage)

    _assert_reuse_rejected_without_changes(backup, stage, before)


def test_changed_database_and_raw_reference_hashes_are_rejected(
    tmp_path: Path,
) -> None:
    backup, stage, fixture = _create_stage(tmp_path)
    archive = next(stage.rglob("archive.sqlite3"))
    raw = next(stage.rglob("*.bin"))
    connection = sqlite3.connect(archive)
    try:
        connection.execute("UPDATE raw_artifacts SET sha256 = ?", ("f" * 64,))
        connection.commit()
    finally:
        connection.close()
    raw.write_bytes(b"tampered stage raw payload")
    before = _snapshot_files(stage)
    source_hashes_before = {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (
            *fixture.archive_paths,
            *fixture.raw_paths,
            fixture.registry_path,
            fixture.story_path,
            fixture.project_metadata_path,
        )
    }

    _assert_reuse_rejected_without_changes(backup, stage, before)
    assert source_hashes_before == {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (
            *fixture.archive_paths,
            *fixture.raw_paths,
            fixture.registry_path,
            fixture.story_path,
            fixture.project_metadata_path,
        )
    }
