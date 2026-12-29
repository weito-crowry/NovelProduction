"""Explicit, size-bounded acquisition of local files into the internal Archive store."""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from novel_core.internal_archive_source_store import (
    DEFAULT_MAX_BYTES,
    InternalArchiveSourceStore,
    StoredSource,
)

__all__ = [
    "LocalFileAcquisitionError",
    "LocalFileChangedError",
    "LocalFileNotAllowedError",
    "LocalFileNotFoundError",
    "LocalFileNotRegularError",
    "LocalFileReadError",
    "LocalFileTooLargeError",
    "acquire_local_file",
]

_READ_CHUNK_BYTES = 64 * 1024


class LocalFileAcquisitionError(RuntimeError):
    """Base error for explicit local-file acquisition failures."""


class LocalFileNotFoundError(LocalFileAcquisitionError):
    """The requested local path does not exist."""


class LocalFileNotRegularError(LocalFileAcquisitionError):
    """The requested local path is not a regular file."""


class LocalFileNotAllowedError(LocalFileAcquisitionError):
    """The resolved local file is outside the caller's allowed root."""


class LocalFileTooLargeError(LocalFileAcquisitionError):
    """The local file exceeds the acquisition byte limit."""


class LocalFileChangedError(LocalFileAcquisitionError):
    """The local file changed while its path or bytes were being checked."""


class LocalFileReadError(LocalFileAcquisitionError):
    """The local file could not be read as a stable regular file."""


def acquire_local_file(
    path: Path,
    store: InternalArchiveSourceStore,
    *,
    allowed_root: Path | None = None,
    owner_project_uuid: str | None = None,
) -> StoredSource:
    """Read one explicitly supplied file and save it through the B1 store API.

    A path-based source identity keeps repeated imports idempotent. New bytes at
    that path become another immutable capture under the same source identity.
    """
    started_at = _timestamp()
    requested_path = _requested_path(path)
    resolved_path = _resolve_regular_file(requested_path)
    resolved_root = _resolve_allowed_root(allowed_root)
    _check_containment(resolved_path, resolved_root)

    limit = min(DEFAULT_MAX_BYTES, store.max_bytes)
    try:
        before_open = resolved_path.stat()
    except OSError as error:
        raise LocalFileReadError("the local file could not be inspected") from error
    if not stat.S_ISREG(before_open.st_mode):
        raise LocalFileNotRegularError("the local path is not a regular file")
    if before_open.st_size > limit:
        raise LocalFileTooLargeError("the local file exceeds the byte limit")

    try:
        with resolved_path.open("rb") as source_file:
            opened = os.fstat(source_file.fileno())
            if not _same_snapshot(before_open, opened):
                raise LocalFileChangedError("the local file changed before it was read")
            content = _read_bounded(source_file, limit)
            finished = os.fstat(source_file.fileno())
    except LocalFileAcquisitionError:
        raise
    except (OSError, ValueError) as error:
        raise LocalFileReadError("the local file could not be read") from error

    if len(content) > limit:
        raise LocalFileTooLargeError("the local file exceeds the byte limit")
    if not _same_snapshot(opened, finished) or len(content) != finished.st_size:
        raise LocalFileChangedError("the local file changed while it was read")
    _check_current_path(requested_path, resolved_path, finished, resolved_root)

    canonical_path = os.path.normcase(str(resolved_path))
    import_name = resolved_path.name
    source_key = f"local-file:{canonical_path}"
    provenance_json = json.dumps(
        {"input_path": canonical_path, "import_name": import_name},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return store.store_source_bytes(
        source_key,
        content,
        seed_kind="unknown",
        provenance_json=provenance_json,
        owner_project_uuid=owner_project_uuid,
        import_name=import_name,
        started_at=started_at,
        finished_at=_timestamp(),
    )


def _requested_path(path: Path) -> Path:
    try:
        return Path(path).expanduser().absolute()
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        raise LocalFileNotFoundError("the local file path is invalid") from error


def _resolve_regular_file(path: Path) -> Path:
    try:
        if not path.exists():
            raise LocalFileNotFoundError("the local file was not found")
        if not path.is_file():
            raise LocalFileNotRegularError("the local path is not a regular file")
        resolved = path.resolve(strict=True)
    except LocalFileAcquisitionError:
        raise
    except (OSError, RuntimeError, ValueError) as error:
        raise LocalFileReadError("the local file path could not be resolved") from error
    if not resolved.is_file():
        raise LocalFileNotRegularError("the resolved local path is not a regular file")
    return resolved


def _resolve_allowed_root(allowed_root: Path | None) -> Path | None:
    if allowed_root is None:
        return None
    try:
        root = Path(allowed_root).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        raise LocalFileNotAllowedError("the allowed root is unavailable") from error
    if not root.is_dir():
        raise LocalFileNotAllowedError("the allowed root is not a directory")
    return root


def _check_containment(path: Path, allowed_root: Path | None) -> None:
    if allowed_root is not None and not path.is_relative_to(allowed_root):
        raise LocalFileNotAllowedError(
            "the resolved local file is outside the allowed root"
        )


def _read_bounded(source_file: BinaryIO, limit: int) -> bytes:
    content = bytearray()
    while len(content) <= limit:
        remaining = limit + 1 - len(content)
        chunk = source_file.read(min(_READ_CHUNK_BYTES, remaining))
        if not chunk:
            break
        content.extend(chunk)
    return bytes(content)


def _same_snapshot(before: os.stat_result, after: os.stat_result) -> bool:
    if before.st_dev != after.st_dev:
        return False
    if before.st_ino or after.st_ino:
        if before.st_ino == 0 or after.st_ino == 0 or before.st_ino != after.st_ino:
            return False
    return before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns


def _check_current_path(
    requested_path: Path,
    resolved_path: Path,
    opened_snapshot: os.stat_result,
    allowed_root: Path | None,
) -> None:
    try:
        current_path = requested_path.resolve(strict=True)
        current_snapshot = current_path.stat()
    except (OSError, RuntimeError, ValueError) as error:
        raise LocalFileChangedError(
            "the local path changed while it was read"
        ) from error
    _check_containment(current_path, allowed_root)
    if current_path != resolved_path or not _same_snapshot(
        opened_snapshot, current_snapshot
    ):
        raise LocalFileChangedError("the local path changed while it was read")


def _timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
