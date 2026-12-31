from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

import novel_core.internal_archive_source_store as source_store_module
from novel_core.integrated_project_registry import IntegratedProjectRegistry
from novel_core.internal_archive_source_store import (
    DEFAULT_MAX_BYTES,
    InternalArchiveSourceStore,
    InternalArchiveStoreNotInitializedError,
    InternalArchiveStoreOwnershipError,
    InternalArchiveStoreSchemaError,
    RawArtifactIntegrityError,
    SourceMetadataConflictError,
    SourcePayloadTooLargeError,
    internal_archive_workspace_path,
)


def _store(
    tmp_path: Path, *, max_bytes: int = DEFAULT_MAX_BYTES
) -> InternalArchiveSourceStore:
    return InternalArchiveSourceStore.initialize(
        tmp_path / "internal-workspace", workspace_id=str(uuid4()), max_bytes=max_bytes
    )


def _counts(store: InternalArchiveSourceStore) -> tuple[int, int, int]:
    with closing(sqlite3.connect(store.database_path)) as connection:
        return tuple(
            int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("sources", "source_captures", "raw_artifacts")
        )


def test_two_sources_share_one_raw_artifact_and_keep_archive_id_scope(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    payload = b"fixture bytes shared by two sources"
    project_uuid = str(uuid4())
    first_workspace_id = str(uuid4())
    second_workspace_id = str(uuid4())
    created_at = "2026-12-27T01:02:03+00:00"
    provenance = '{"fixture":"two-source-dedup"}'

    first = store.store_source_bytes(
        "https://fixture.invalid/first",
        payload,
        seed_kind="thread",
        created_at=created_at,
        provenance_json=provenance,
        archive_workspace_id=first_workspace_id,
        archive_project_uuid=project_uuid,
        archive_source_id=14,
        import_name="first.bin",
    )
    second = store.store_source_bytes(
        "https://fixture.invalid/second",
        payload,
        seed_kind="thread",
        created_at=created_at,
        provenance_json=provenance,
        archive_workspace_id=second_workspace_id,
        archive_project_uuid=project_uuid,
        archive_source_id=14,
        import_name="second.bin",
    )

    expected_hash = hashlib.sha256(payload).hexdigest()
    assert first.source.source_id != second.source.source_id
    assert first.source.archive_source_id == second.source.archive_source_id == 14
    assert first.source.archive_workspace_id == first_workspace_id
    assert second.source.archive_workspace_id == second_workspace_id
    assert first.source.created_at == second.source.created_at == created_at
    assert first.source.provenance_json == second.source.provenance_json == provenance
    assert (
        first.capture.artifact.sha256 == second.capture.artifact.sha256 == expected_hash
    )
    assert first.capture.artifact.relative_path == f"raw/{expected_hash}.bin"
    assert (store.raw_root / f"{expected_hash}.bin").read_bytes() == payload
    assert _counts(store) == (2, 2, 1)
    assert not list(store.raw_root.glob(".raw-*.tmp"))


def test_same_source_and_bytes_are_idempotent_and_persist_after_reopen(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    source_key = "fixture:stable-source"
    payload = b"source persists across process restart"
    created_at = "2026-12-26T18:20:30Z"
    first = store.store_source_bytes(
        source_key,
        payload,
        seed_kind="aggregator_article",
        created_at=created_at,
        provenance_json='{"source":"fixture"}',
        started_at="2026-12-27T02:00:00+00:00",
        finished_at="2026-12-27T02:00:01+00:00",
    )
    repeated = store.store_source_bytes(
        source_key,
        payload,
        seed_kind="aggregator_article",
        created_at=created_at,
        provenance_json='{"source":"fixture"}',
        started_at="2026-12-27T03:00:00+00:00",
        finished_at="2026-12-27T03:00:01+00:00",
    )

    reopened = InternalArchiveSourceStore.open(store.root)
    persisted = reopened.get_source(first.source.source_id)
    assert first.source.source_id == repeated.source.source_id
    assert first.capture.capture_id == repeated.capture.capture_id
    assert repeated.reused is True
    assert persisted == first.source
    assert reopened.read_raw(first.capture.artifact.sha256) == payload
    assert _counts(reopened) == (1, 1, 1)


def test_same_identity_with_changed_provenance_is_rejected(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.store_source_bytes(
        "fixture:identity", b"one", provenance_json='{"revision":1}'
    )

    with pytest.raises(SourceMetadataConflictError):
        store.store_source_bytes(
            "fixture:identity", b"two", provenance_json='{"revision":2}'
        )

    assert _counts(store) == (1, 1, 1)


def test_integrated_project_ownership_isolated_inside_one_archive_workspace(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    first_project = str(uuid4())
    second_project = str(uuid4())
    payload = b"same local fixture file content"
    first = store.store_source_bytes(
        "local-file:/fixture/source.html",
        payload,
        owner_project_uuid=first_project,
    )
    second = store.store_source_bytes(
        "local-file:/fixture/source.html",
        payload,
        owner_project_uuid=second_project,
    )

    assert first.source.source_id != second.source.source_id
    assert store.list_sources(owner_project_uuid=first_project) == (1, (first.source,))
    assert store.list_captures(owner_project_uuid=second_project) == (
        1,
        (store.get_capture(second.capture.capture_id),),
    )
    assert (
        store.get_source(first.source.source_id, owner_project_uuid=second_project)
        is None
    )
    assert (
        store.get_capture(first.capture.capture_id, owner_project_uuid=second_project)
        is None
    )


def test_v2_store_migrates_owner_scope_only_when_opened_for_initialization(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    with closing(sqlite3.connect(store.database_path)) as connection:
        connection.execute("ALTER TABLE sources DROP COLUMN owner_project_uuid")
        connection.execute("PRAGMA user_version = 2")

    reopened = InternalArchiveSourceStore.open(store.root)

    with closing(sqlite3.connect(reopened.database_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 4
        columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(sources)")
        }
    assert "owner_project_uuid" in columns


def test_corrupted_existing_raw_hash_is_preserved_and_rejected(tmp_path: Path) -> None:
    store = _store(tmp_path)
    payload = b"expected artifact bytes"
    digest = hashlib.sha256(payload).hexdigest()
    corrupt_path = store.raw_root / f"{digest}.bin"
    corrupt_path.write_bytes(b"x" * len(payload))

    with pytest.raises(RawArtifactIntegrityError, match="checksum mismatch"):
        store.store_source_bytes("fixture:corrupt", payload)

    assert corrupt_path.read_bytes() == b"x" * len(payload)
    assert _counts(store) == (0, 0, 0)


def test_partial_temporary_write_is_cleaned_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)

    def fail_after_partial_write(file, content: bytes) -> None:
        file.write(content[:3])
        raise OSError("simulated partial raw write")

    monkeypatch.setattr(source_store_module, "_write_payload", fail_after_partial_write)
    with pytest.raises(RawArtifactIntegrityError, match="could not be stored"):
        store.store_source_bytes("fixture:partial", b"payload with multiple bytes")

    assert list(store.raw_root.iterdir()) == []
    assert _counts(store) == (0, 0, 0)


def test_metadata_failure_rolls_back_and_removes_new_raw_file(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with closing(sqlite3.connect(store.database_path)) as connection:
        with connection:
            connection.execute(
                """CREATE TRIGGER reject_source_capture
                   BEFORE INSERT ON source_captures
                   BEGIN SELECT RAISE(ABORT, 'simulated metadata failure'); END"""
            )

    with pytest.raises(sqlite3.IntegrityError, match="simulated metadata failure"):
        store.store_source_bytes("fixture:rollback", b"new raw data")

    assert list(store.raw_root.iterdir()) == []
    assert _counts(store) == (0, 0, 0)


def test_large_payload_is_rejected_before_any_storage_write(tmp_path: Path) -> None:
    store = _store(tmp_path, max_bytes=4)

    with pytest.raises(SourcePayloadTooLargeError):
        store.store_source_bytes("fixture:too-large", b"12345")

    assert list(store.raw_root.iterdir()) == []
    assert _counts(store) == (0, 0, 0)


def test_invalid_utf8_bytes_are_preserved_exactly(tmp_path: Path) -> None:
    store = _store(tmp_path)
    payload = b"\xff\xfe\x80\x00\xc3 raw bytes"

    result = store.store_source_bytes("fixture:binary", payload, import_name="raw.dat")

    assert store.read_raw(result.capture.artifact.sha256) == payload
    assert result.capture.source_kind == "local_file"
    assert result.capture.import_name == "raw.dat"


def test_open_does_not_initialize_missing_or_existing_aaarchive_workspace(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(InternalArchiveStoreNotInitializedError):
        InternalArchiveSourceStore.open(missing)
    assert not missing.exists()

    archive_workspace = tmp_path / "existing-aaarchive"
    archive_workspace.mkdir()
    archive_db = archive_workspace / "archive.sqlite3"
    archive_db.write_bytes(b"AAArchive database sentinel")
    archive_db_mtime = archive_db.stat().st_mtime_ns
    raw_root = archive_workspace / "raw"
    raw_root.mkdir()
    raw_file = raw_root / "existing.bin"
    raw_file.write_bytes(b"AAArchive raw sentinel")
    before = {
        archive_db.name: archive_db.read_bytes(),
        "raw/existing.bin": raw_file.read_bytes(),
    }

    with pytest.raises(InternalArchiveStoreOwnershipError):
        InternalArchiveSourceStore.open(archive_workspace)
    with pytest.raises(InternalArchiveStoreOwnershipError):
        InternalArchiveSourceStore.initialize(archive_workspace)

    assert archive_db.read_bytes() == before[archive_db.name]
    assert archive_db.stat().st_mtime_ns == archive_db_mtime
    assert raw_file.read_bytes() == before["raw/existing.bin"]
    assert not (archive_workspace / "source-store.sqlite3").exists()


def test_open_rejects_store_with_unsupported_schema_version(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with closing(sqlite3.connect(store.database_path)) as connection:
        with connection:
            connection.execute("PRAGMA user_version = 5")

    with pytest.raises(InternalArchiveStoreSchemaError):
        InternalArchiveSourceStore.open(store.root)


def test_hidden_workspace_path_is_outside_novel_data_root(tmp_path: Path) -> None:
    data_root = tmp_path / "novel-data"
    story_db = data_root / "existing-story" / "story.db"
    story_db.parent.mkdir(parents=True)
    story_db.write_bytes(b"existing story database sentinel")
    registry = IntegratedProjectRegistry(data_root)
    registry.initialize()
    project = registry.register_project(novel_slug="existing-story")
    registry_before = registry.database_path.read_bytes()
    workspace_id = str(uuid4())
    workspace_path = internal_archive_workspace_path(data_root, workspace_id)
    store = InternalArchiveSourceStore.initialize(
        workspace_path, workspace_id=workspace_id
    )

    assert not workspace_path.is_relative_to(data_root)
    assert ".novelproduction-internal-archive" in workspace_path.parts
    assert store.workspace_id == workspace_id
    assert registry.get(project.integrated_project_id) == project
    assert registry.database_path.read_bytes() == registry_before
    assert story_db.read_bytes() == b"existing story database sentinel"
