from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

import pytest

import novel_core.internal_archive_source_store as source_store_module
from novel_core.internal_archive_local_file_acquisition import (
    LocalFileChangedError,
    LocalFileNotAllowedError,
    LocalFileNotFoundError,
    LocalFileNotRegularError,
    LocalFileReadError,
    LocalFileTooLargeError,
    acquire_local_file,
)
from novel_core.internal_archive_source_store import (
    DEFAULT_MAX_BYTES,
    InternalArchiveSourceStore,
    RawArtifactIntegrityError,
    SourceMetadataConflictError,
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


def test_acquires_one_explicit_file_and_keeps_path_and_capture_metadata(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    allowed_root = tmp_path / "originals"
    allowed_root.mkdir()
    source_path = allowed_root / "episode.txt"
    payload = b"local original bytes"
    source_path.write_bytes(payload)

    result = acquire_local_file(source_path, store, allowed_root=allowed_root)

    assert result.source.source_key == (
        f"local-file:{os.path.normcase(str(source_path.resolve()))}"
    )
    assert json.loads(result.source.provenance_json) == {
        "input_path": os.path.normcase(str(source_path.resolve())),
        "import_name": "episode.txt",
    }
    assert result.capture.source_kind == "local_file"
    assert result.capture.import_name == "episode.txt"
    assert result.capture.started_at
    assert result.capture.finished_at
    assert result.capture.artifact.sha256 == hashlib.sha256(payload).hexdigest()
    assert store.read_raw(result.capture.artifact.sha256) == payload


def test_repeated_file_acquisition_is_idempotent(tmp_path: Path) -> None:
    store = _store(tmp_path)
    source_path = tmp_path / "episode.txt"
    source_path.write_bytes(b"same file bytes")

    first = acquire_local_file(source_path, store)
    repeated = acquire_local_file(source_path, store)

    assert repeated.source.source_id == first.source.source_id
    assert repeated.capture.capture_id == first.capture.capture_id
    assert repeated.reused is True
    assert _counts(store) == (1, 1, 1)


def test_different_sources_with_same_bytes_share_one_raw_artifact(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    first_path = tmp_path / "first.txt"
    second_path = tmp_path / "second.txt"
    first_path.write_bytes(b"shared local content")
    second_path.write_bytes(b"shared local content")

    first = acquire_local_file(first_path, store)
    second = acquire_local_file(second_path, store)

    assert first.source.source_id != second.source.source_id
    assert first.capture.artifact.sha256 == second.capture.artifact.sha256
    assert _counts(store) == (2, 2, 1)


def test_new_bytes_at_same_path_append_a_capture_without_replacing_raw(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    source_path = tmp_path / "changing.txt"
    first_bytes = b"first version"
    second_bytes = b"second version"
    source_path.write_bytes(first_bytes)

    first = acquire_local_file(source_path, store)
    source_path.write_bytes(second_bytes)
    second = acquire_local_file(source_path, store)

    assert second.source.source_id == first.source.source_id
    assert second.capture.capture_id != first.capture.capture_id
    assert first.capture.artifact.sha256 != second.capture.artifact.sha256
    assert store.read_raw(first.capture.artifact.sha256) == first_bytes
    assert store.read_raw(second.capture.artifact.sha256) == second_bytes
    assert _counts(store) == (1, 2, 2)


@pytest.mark.parametrize("payload", [b"\xff\xfe\x80\x00", b""])
def test_binary_and_empty_files_are_preserved_exactly(
    tmp_path: Path, payload: bytes
) -> None:
    store = _store(tmp_path)
    source_path = tmp_path / "bytes.bin"
    source_path.write_bytes(payload)

    result = acquire_local_file(source_path, store)

    assert store.read_raw(result.capture.artifact.sha256) == payload
    assert result.capture.artifact.size_bytes == len(payload)


def test_store_specific_size_boundary_is_accepted_and_oversize_is_rejected(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path, max_bytes=4)
    boundary_path = tmp_path / "boundary.bin"
    oversized_path = tmp_path / "oversized.bin"
    boundary_path.write_bytes(b"1234")
    oversized_path.write_bytes(b"12345")

    result = acquire_local_file(boundary_path, store)
    before = _counts(store)
    with pytest.raises(LocalFileTooLargeError):
        acquire_local_file(oversized_path, store)

    assert store.read_raw(result.capture.artifact.sha256) == b"1234"
    assert _counts(store) == before


def test_default_32_mib_boundary_is_accepted(tmp_path: Path) -> None:
    store = _store(tmp_path)
    source_path = tmp_path / "at-limit.bin"
    payload = b"x" * DEFAULT_MAX_BYTES
    source_path.write_bytes(payload)

    result = acquire_local_file(source_path, store)

    assert result.capture.artifact.size_bytes == DEFAULT_MAX_BYTES
    assert result.capture.artifact.sha256 == hashlib.sha256(payload).hexdigest()


def test_default_oversize_file_is_rejected_before_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    source_path = tmp_path / "over-limit.bin"
    with source_path.open("wb") as file:
        file.truncate(DEFAULT_MAX_BYTES + 1)
    original_open = Path.open
    opened: list[Path] = []

    def record_open(path: Path, *args: object, **kwargs: object) -> BinaryIO:
        if path == source_path.resolve():
            opened.append(path)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", record_open)
    with pytest.raises(LocalFileTooLargeError):
        acquire_local_file(source_path, store)

    assert opened == []
    assert _counts(store) == (0, 0, 0)


@pytest.mark.parametrize("path_kind", ["missing", "directory", "outside-root"])
def test_invalid_path_is_rejected_without_store_writes(
    tmp_path: Path, path_kind: str
) -> None:
    store = _store(tmp_path)
    allowed_root = tmp_path / "allowed"
    allowed_root.mkdir()
    if path_kind == "missing":
        source_path = allowed_root / "missing.txt"
        expected_error = LocalFileNotFoundError
    elif path_kind == "directory":
        source_path = allowed_root
        expected_error = LocalFileNotRegularError
    else:
        source_path = tmp_path / "outside.txt"
        source_path.write_bytes(b"outside")
        expected_error = LocalFileNotAllowedError

    with pytest.raises(expected_error):
        acquire_local_file(source_path, store, allowed_root=allowed_root)

    assert _counts(store) == (0, 0, 0)
    assert list(store.raw_root.iterdir()) == []


def test_symlink_escape_from_allowed_root_is_rejected(tmp_path: Path) -> None:
    store = _store(tmp_path)
    allowed_root = tmp_path / "allowed"
    allowed_root.mkdir()
    outside_path = tmp_path / "outside.txt"
    outside_path.write_bytes(b"outside")
    link_path = allowed_root / "linked.txt"
    try:
        link_path.symlink_to(outside_path)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"symlink creation is unavailable on this platform: {error}")

    with pytest.raises(LocalFileNotAllowedError):
        acquire_local_file(link_path, store, allowed_root=allowed_root)

    assert _counts(store) == (0, 0, 0)


def test_partial_read_failure_does_not_call_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    source_path = tmp_path / "partial.txt"
    source_path.write_bytes(b"content that is interrupted during read")
    original_open = Path.open

    class FailingReader:
        def __init__(self, source_file: BinaryIO) -> None:
            self.source_file = source_file
            self.read_count = 0

        def __enter__(self) -> FailingReader:
            return self

        def __exit__(self, *args: object) -> None:
            self.source_file.close()

        def fileno(self) -> int:
            return self.source_file.fileno()

        def read(self, size: int = -1) -> bytes:
            self.read_count += 1
            if self.read_count == 1:
                return self.source_file.read(min(3, size))
            raise OSError("simulated read failure")

    def failing_open(path: Path, *args: object, **kwargs: object) -> BinaryIO:
        source_file = original_open(path, *args, **kwargs)
        if path == source_path.resolve():
            return FailingReader(source_file)  # type: ignore[return-value]
        return source_file

    monkeypatch.setattr(Path, "open", failing_open)
    with pytest.raises(LocalFileReadError):
        acquire_local_file(source_path, store)

    assert _counts(store) == (0, 0, 0)
    assert list(store.raw_root.iterdir()) == []


def test_store_write_failure_rolls_back_source_and_raw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    source_path = tmp_path / "write-failure.txt"
    source_path.write_bytes(b"new raw data")

    def fail_after_partial_write(file, content: bytes) -> None:
        file.write(content[:3])
        raise OSError("simulated partial raw write")

    monkeypatch.setattr(source_store_module, "_write_payload", fail_after_partial_write)
    with pytest.raises(RawArtifactIntegrityError, match="could not be stored"):
        acquire_local_file(source_path, store)

    assert _counts(store) == (0, 0, 0)
    assert list(store.raw_root.iterdir()) == []


def test_local_acquisition_never_changes_archive_database_or_raw_input(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    archive_root = tmp_path / "aaarchive-shaped"
    raw_root = archive_root / "raw"
    raw_root.mkdir(parents=True)
    archive_db = archive_root / "archive.sqlite3"
    raw_file = raw_root / "fixture.bin"
    archive_db.write_bytes(b"archive database sentinel")
    raw_file.write_bytes(b"archive raw sentinel")
    before = {
        archive_db: (archive_db.read_bytes(), archive_db.stat().st_mtime_ns),
        raw_file: (raw_file.read_bytes(), raw_file.stat().st_mtime_ns),
    }

    result = acquire_local_file(raw_file, store, allowed_root=archive_root)

    assert store.read_raw(result.capture.artifact.sha256) == b"archive raw sentinel"
    for path, (content, modified_ns) in before.items():
        assert path.read_bytes() == content
        assert path.stat().st_mtime_ns == modified_ns


def test_b1_metadata_conflict_remains_visible_through_acquisition(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    source_path = tmp_path / "conflict.txt"
    source_path.write_bytes(b"original")
    acquire_local_file(source_path, store)
    source_key = f"local-file:{os.path.normcase(str(source_path.resolve()))}"

    with pytest.raises(SourceMetadataConflictError):
        store.store_source_bytes(
            source_key,
            b"different metadata",
            provenance_json='{"input_path":"different","import_name":"conflict.txt"}',
            import_name="conflict.txt",
        )


def test_changed_path_during_read_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    source_path = tmp_path / "changed.txt"
    source_path.write_bytes(b"stable before open")
    original_open = Path.open

    def replace_after_open(path: Path, *args: object, **kwargs: object) -> BinaryIO:
        stream = original_open(path, *args, **kwargs)
        if path == source_path.resolve():
            with original_open(source_path, "wb") as replacement:
                replacement.write(b"replacement content")
        return stream

    monkeypatch.setattr(Path, "open", replace_after_open)
    with pytest.raises(LocalFileChangedError):
        acquire_local_file(source_path, store)

    assert _counts(store) == (0, 0, 0)
