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
    cli,
    operations,
    restore_stage,
    verify_backup,
)
from novel_core.phase6_backup.models import SourceRoot


def test_interrupted_backup_resumes_from_copied_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = make_fixture(tmp_path)
    selected_id = str(uuid4())
    destination_root = tmp_path / "backup-sets"
    original_copy = operations.sha256_stream_copy
    calls = 0

    def interrupt_once(source: Path, destination: Path) -> tuple[int, str]:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("fixture interruption")
        return original_copy(source, destination)

    monkeypatch.setattr(operations, "sha256_stream_copy", interrupt_once)
    with pytest.raises(BackupError, match="backup_operation_failed"):
        backup_set(
            roots=fixture.roots,
            destination_root=destination_root,
            backup_set_id=selected_id,
            evidence=make_evidence(fixture.roots),
        )
    work = destination_root / f".{selected_id}.wip"
    state = json.loads((work / "operation-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "incomplete"
    assert len(state["copied_asset_ids"]) == 1
    for key in (
        "last_failure_phase_code",
        "last_failure_exception_type",
        "last_failure_errno",
        "last_failure_winerror",
        "last_failure_asset_ordinal",
        "last_failure_asset_kind",
    ):
        state.pop(key, None)
    (work / "operation-state.json").write_text(
        json.dumps(state, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )

    monkeypatch.setattr(operations, "sha256_stream_copy", original_copy)
    resumed = backup_set(
        roots=fixture.roots,
        destination_root=destination_root,
        backup_set_id=selected_id,
        evidence=make_evidence(fixture.roots),
        resume=True,
    )
    assert resumed.status == "complete"
    assert not work.exists()
    assert verify_backup(resumed.path)["status"] == "complete"


def test_interrupted_backup_records_private_safe_diagnostics_and_redacts_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fixture = make_fixture(tmp_path)
    selected_id = str(uuid4())
    destination_root = tmp_path / "backup-sets"
    expected_asset_kind = operations.inventory_sources(fixture.roots).assets[1].kind
    private_message = "PRIVATE_EXCEPTION_MESSAGE_SENTINEL"
    private_path = str(fixture.archive_paths[0])
    injected = OSError(13, private_message, private_path)
    original_copy = operations.sha256_stream_copy
    calls = 0

    def interrupt_on_second_asset(source: Path, destination: Path) -> tuple[int, str]:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise injected
        return original_copy(source, destination)

    monkeypatch.setattr(operations, "sha256_stream_copy", interrupt_on_second_asset)
    with pytest.raises(BackupError, match="backup_operation_failed"):
        backup_set(
            roots=fixture.roots,
            destination_root=destination_root,
            backup_set_id=selected_id,
            evidence=make_evidence(fixture.roots),
        )

    work = destination_root / f".{selected_id}.wip"
    state_text = (work / "operation-state.json").read_text(encoding="utf-8")
    state = json.loads(state_text)
    assert state["last_error_code"] == "unexpected_error"
    diagnostic = {
        key: state[key]
        for key in (
            "last_failure_phase_code",
            "last_failure_exception_type",
            "last_failure_errno",
            "last_failure_winerror",
            "last_failure_asset_ordinal",
            "last_failure_asset_kind",
        )
    }
    assert {key for key in state if key.startswith("last_failure_")} == set(diagnostic)
    assert diagnostic["last_failure_phase_code"] == "asset_copy"
    assert diagnostic["last_failure_exception_type"] == type(injected).__name__
    assert diagnostic["last_failure_errno"] == injected.errno
    assert diagnostic["last_failure_winerror"] == getattr(injected, "winerror", None)
    assert diagnostic["last_failure_asset_ordinal"] == 2
    assert diagnostic["last_failure_asset_kind"] == expected_asset_kind
    for key in ("last_failure_errno", "last_failure_winerror"):
        value = diagnostic[key]
        assert value is None or (isinstance(value, int) and not isinstance(value, bool))
    diagnostic_text = json.dumps(diagnostic)
    assert private_message not in diagnostic_text
    assert private_path not in diagnostic_text
    assert "traceback" not in diagnostic_text.lower()
    assert selected_id not in diagnostic_text

    def fail_cli(_args: object) -> int:
        raise BackupError("backup_operation_failed") from injected

    monkeypatch.setattr(cli, "_backup", fail_cli)
    exit_code = cli.main(
        [
            "backup",
            "--root",
            f"archive:fixture={fixture.archive_paths[0].parent}",
            "--destination-root",
            str(tmp_path / "cli-destination"),
            "--backup-set-id",
            selected_id,
        ]
    )
    output = capsys.readouterr()
    assert exit_code == 2
    assert json.loads(output.out) == {
        "report_version": 1,
        "status": "failed",
        "error_code": "backup_operation_failed",
    }
    assert private_message not in output.out + output.err
    assert private_path not in output.out + output.err
    assert "traceback" not in (output.out + output.err).lower()


def test_backup_diagnostics_omit_non_integer_os_codes() -> None:
    class NonIntegerCodeError(RuntimeError):
        errno = "13"
        winerror = 13.5

    injected = NonIntegerCodeError("PRIVATE_EXCEPTION_MESSAGE_SENTINEL")

    diagnostic = operations._failure_diagnostics(
        injected,
        {"phase_code": "asset_copy", "asset_ordinal": 1, "asset_kind": "raw_artifact"},
    )

    assert diagnostic["last_failure_errno"] is None
    assert diagnostic["last_failure_winerror"] is None


def test_backup_diagnostic_state_write_failure_preserves_original_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = make_fixture(tmp_path)
    selected_id = str(uuid4())
    destination_root = tmp_path / "backup-sets"
    injected = OSError(5, "PRIVATE_COPY_EXCEPTION_SENTINEL")
    state_write_failure = OSError("PRIVATE_STATE_WRITE_EXCEPTION_SENTINEL")
    original_atomic_write = operations.atomic_write_json

    def fail_copy(_source: Path, _destination: Path) -> tuple[int, str]:
        raise injected

    def fail_diagnostic_write(path: Path, document: dict[str, object]) -> None:
        if (
            path.name == "operation-state.json"
            and document.get("status") == "incomplete"
        ):
            raise state_write_failure
        original_atomic_write(path, document)

    monkeypatch.setattr(operations, "sha256_stream_copy", fail_copy)
    monkeypatch.setattr(operations, "atomic_write_json", fail_diagnostic_write)
    with pytest.raises(BackupError, match="backup_operation_failed") as raised:
        backup_set(
            roots=fixture.roots,
            destination_root=destination_root,
            backup_set_id=selected_id,
            evidence=make_evidence(fixture.roots),
        )

    assert raised.value.__cause__ is injected


def test_interrupted_backup_rejects_a_damaged_copied_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = make_fixture(tmp_path)
    selected_id = str(uuid4())
    destination_root = tmp_path / "backup-sets"
    original_copy = operations.sha256_stream_copy
    calls = 0

    def interrupt_once(source: Path, destination: Path) -> tuple[int, str]:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("fixture interruption")
        return original_copy(source, destination)

    monkeypatch.setattr(operations, "sha256_stream_copy", interrupt_once)
    with pytest.raises(BackupError, match="backup_operation_failed"):
        backup_set(
            roots=fixture.roots,
            destination_root=destination_root,
            backup_set_id=selected_id,
            evidence=make_evidence(fixture.roots),
        )
    work = destination_root / f".{selected_id}.wip"
    state = json.loads((work / "operation-state.json").read_text(encoding="utf-8"))
    copied_id = state["copied_asset_ids"][0]
    record = next(
        item for item in state["expected_assets"] if item["asset_id"] == copied_id
    )
    damaged = work.joinpath(*Path(record["backup_relative_path"]).parts)
    damaged.write_bytes(b"tampered")

    monkeypatch.setattr(operations, "sha256_stream_copy", original_copy)
    with pytest.raises(BackupError, match="backup_operation_asset_mismatch"):
        backup_set(
            roots=fixture.roots,
            destination_root=destination_root,
            backup_set_id=selected_id,
            evidence=make_evidence(fixture.roots),
            resume=True,
        )
    assert damaged.read_bytes() == b"tampered"
    assert not (destination_root / selected_id).exists()


def test_insufficient_space_fails_before_creating_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = make_fixture(tmp_path)

    def insufficient(*_args: object, **_kwargs: object) -> None:
        raise BackupError("insufficient_destination_space")

    monkeypatch.setattr(operations, "check_capacity", insufficient)
    destination = tmp_path / "backup-sets"
    with pytest.raises(BackupError, match="insufficient_destination_space"):
        backup_set(
            roots=fixture.roots,
            destination_root=destination,
            backup_set_id=str(uuid4()),
            evidence=make_evidence(fixture.roots),
        )
    assert not destination.exists()


def test_interrupted_restore_resumes_without_publishing_partial_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = make_fixture(tmp_path)
    backup = backup_set(
        roots=fixture.roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(fixture.roots),
    )
    stage = tmp_path / "stages" / "isolated"
    original_copy = operations.sha256_stream_copy
    calls = 0

    def interrupt_once(source: Path, destination: Path) -> tuple[int, str]:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("fixture interruption")
        return original_copy(source, destination)

    monkeypatch.setattr(operations, "sha256_stream_copy", interrupt_once)
    with pytest.raises(BackupError, match="restore_operation_failed"):
        restore_stage(backup_path=backup.path, stage_path=stage)
    work = operations.restore_work_path(stage, backup.backup_set_id)
    assert work.is_dir()
    assert not stage.exists()
    state = json.loads((work / "operation-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "incomplete"
    assert len(state["copied_asset_ids"]) == 1

    monkeypatch.setattr(operations, "sha256_stream_copy", original_copy)
    restored = restore_stage(
        backup_path=backup.path,
        stage_path=stage,
        resume=True,
    )
    assert restored.status == "complete"
    assert stage.is_dir()
    assert not work.exists()


def test_interrupted_restore_rejects_a_damaged_copied_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = make_fixture(tmp_path)
    backup = backup_set(
        roots=fixture.roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(fixture.roots),
    )
    stage = tmp_path / "stages" / "isolated"
    original_copy = operations.sha256_stream_copy
    calls = 0

    def interrupt_once(source: Path, destination: Path) -> tuple[int, str]:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("fixture interruption")
        return original_copy(source, destination)

    monkeypatch.setattr(operations, "sha256_stream_copy", interrupt_once)
    with pytest.raises(BackupError, match="restore_operation_failed"):
        restore_stage(backup_path=backup.path, stage_path=stage)
    work = operations.restore_work_path(stage, backup.backup_set_id)
    state = json.loads((work / "operation-state.json").read_text(encoding="utf-8"))
    copied_id = state["copied_asset_ids"][0]
    record = next(
        item for item in state["expected_assets"] if item["asset_id"] == copied_id
    )
    damaged = work.joinpath(*Path(record["backup_relative_path"]).parts)
    damaged.write_bytes(b"tampered")

    monkeypatch.setattr(operations, "sha256_stream_copy", original_copy)
    with pytest.raises(BackupError, match="restore_operation_asset_mismatch"):
        restore_stage(backup_path=backup.path, stage_path=stage, resume=True)
    assert damaged.read_bytes() == b"tampered"
    assert not stage.exists()


def test_owned_incomplete_operation_can_be_discarded(tmp_path: Path) -> None:
    selected_id = str(uuid4())
    destination = tmp_path / "backup-sets"
    work = destination / f".{selected_id}.wip"
    work.mkdir(parents=True)
    (work / "operation-state.json").write_text(
        json.dumps(
            {
                "operation_kind": "backup",
                "backup_set_id": selected_id,
                "status": "incomplete",
                "expected_assets": [],
                "copied_asset_ids": [],
            }
        ),
        encoding="utf-8",
    )
    operations.discard_incomplete(
        operation_kind="backup", operation_id=selected_id, work_path=work
    )
    assert not work.exists()


def test_internal_archive_independent_stores_and_raw_are_all_enumerated(
    tmp_path: Path,
) -> None:
    internal_root = tmp_path / ".novelproduction-internal-archive"
    workspace = internal_root / "workspaces" / "workspace-1"
    raw_root = workspace / "raw"
    raw_root.mkdir(parents=True)
    raw_content = b"internal archive fixture"
    import hashlib

    digest = hashlib.sha256(raw_content).hexdigest()
    (raw_root / f"{digest}.bin").write_bytes(raw_content)
    names = (
        "source-store.sqlite3",
        "post-parse.sqlite3",
        "post-classification.sqlite3",
        "post-semantic-tasks.sqlite3",
        "post-curation.sqlite3",
        "post-episode-restores.sqlite3",
    )
    for name in names:
        path = workspace / name
        connection = sqlite3.connect(path)
        try:
            if name == "source-store.sqlite3":
                connection.executescript(
                    "CREATE TABLE raw_artifacts("
                    "sha256 TEXT, size_bytes INTEGER, relative_path TEXT);"
                )
                connection.execute(
                    "INSERT INTO raw_artifacts VALUES (?, ?, ?)",
                    (digest, len(raw_content), f"raw/{digest}.bin"),
                )
            connection.execute("PRAGMA user_version=1")
            connection.commit()
        finally:
            connection.close()
    roots = (SourceRoot("internal_archive", "internal", internal_root),)
    selected = operations.inventory_sources(roots)
    assert len(selected.databases) == 6
    assert sum(item.kind == "raw_artifact" for item in selected.assets) == 1
    result = backup_set(
        roots=roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(roots),
    )
    manifest = json.loads((result.path / "manifest.json").read_text(encoding="utf-8"))
    assert result.status == "complete"
    assert len(manifest["databases"]) == 6
    assert manifest["checks"]["raw_artifacts"]["reference_count"] == 1


def test_source_root_and_destination_overlap_is_rejected(tmp_path: Path) -> None:
    fixture = make_fixture(tmp_path)
    with pytest.raises(BackupError, match="source_destination_overlap"):
        backup_set(
            roots=fixture.roots,
            destination_root=fixture.story_path.parent / "backup",
            backup_set_id=str(uuid4()),
            evidence=make_evidence(fixture.roots),
        )
