"""Explicit local-fixture store for internal Archive source captures."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Literal, Protocol
from uuid import uuid4

from novel_core._internal_archive_source_store_legacy_entry import (
    _InternalArchiveSourceStoreLegacyMixin,
)
from novel_core._internal_archive_source_store_read import (
    _InternalArchiveSourceStoreReader,
)
from novel_core._internal_archive_source_store_support import (
    _SEED_KINDS,
    DEFAULT_MAX_BYTES,
    InternalArchiveSource,
    InternalArchiveStoreError,
    InternalArchiveStoreNotInitializedError,
    InternalArchiveStoreOwnershipError,
    InternalArchiveStoreSchemaError,
    LegacyFetchRecord,
    LegacyFetchRecordInput,
    LegacySourceHistoryConflictError,
    LegacySourceHistoryImportResult,
    LegacySourceSeedInput,
    LegacySourceSeedRecord,
    RawArtifact,
    RawArtifactIntegrityError,
    RawArtifactNotFoundError,
    SourceCapture,
    SourceCaptureRecord,
    SourceMetadataConflictError,
    SourcePayloadTooLargeError,
    StoredSource,
    _artifact_from_row,
    _canonical_uuid,
    _capture_from_row,
    _check_source_metadata,
    _create_schema,
    _datetime_text,
    _migrate_v1_to_v2,
    _migrate_v2_to_v3,
    _migrate_v3_to_v4,
    _source_from_row,
    _source_identity_key,
    _timestamp,
    _validate_archive_origin,
    _validate_max_bytes,
    _validate_provenance,
    _validate_schema,
    _validate_source_key,
)

__all__ = [
    "DEFAULT_MAX_BYTES",
    "InternalArchiveSource",
    "InternalArchiveSourceStore",
    "InternalArchiveStoreError",
    "InternalArchiveStoreNotInitializedError",
    "InternalArchiveStoreOwnershipError",
    "InternalArchiveStoreSchemaError",
    "LegacyFetchRecord",
    "LegacyFetchRecordInput",
    "LegacySourceHistoryConflictError",
    "LegacySourceHistoryImportResult",
    "LegacySourceSeedInput",
    "LegacySourceSeedRecord",
    "RawArtifact",
    "RawArtifactIntegrityError",
    "RawArtifactNotFoundError",
    "SourceCapture",
    "SourceCaptureRecord",
    "SourceMetadataConflictError",
    "SourcePayloadTooLargeError",
    "StoredSource",
    "internal_archive_workspace_path",
]

_DATABASE_NAME = "source-store.sqlite3"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class _WritableBytes(Protocol):
    def write(self, content: bytes) -> int: ...


def internal_archive_workspace_path(data_root: Path, workspace_id: str) -> Path:
    """Return the hidden sibling workspace path outside Novel project discovery."""
    canonical_workspace_id = _canonical_uuid(workspace_id, "workspace_id")
    resolved_data_root = Path(data_root).expanduser().resolve()
    return (
        resolved_data_root.parent
        / ".novelproduction-internal-archive"
        / "workspaces"
        / canonical_workspace_id
    )


class InternalArchiveSourceStore(
    _InternalArchiveSourceStoreLegacyMixin, _InternalArchiveSourceStoreReader
):
    """Store local source metadata and immutable raw bytes in one new workspace."""

    def __init__(self, workspace_root: Path, *, max_bytes: int) -> None:
        self.root = workspace_root
        self.database_path = workspace_root / _DATABASE_NAME
        self.raw_root = workspace_root / "raw"
        self.max_bytes = max_bytes
        self._read_only = False

    @classmethod
    def initialize(
        cls,
        workspace_root: Path,
        *,
        workspace_id: str | None = None,
        now: datetime | None = None,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> InternalArchiveSourceStore:
        """Explicitly create a new internal workspace; never adopt an AAArchive one."""
        _validate_max_bytes(max_bytes)
        root = Path(workspace_root).expanduser().resolve()
        database_path = root / _DATABASE_NAME
        archive_database = root / "archive.sqlite3"
        if archive_database.exists() or archive_database.is_symlink():
            raise InternalArchiveStoreOwnershipError(
                "the path contains an AAArchive workspace database"
            )
        if database_path.exists() or database_path.is_symlink():
            store = cls.open(root, max_bytes=max_bytes)
            if workspace_id is not None and store.workspace_id != _canonical_uuid(
                workspace_id, "workspace_id"
            ):
                raise InternalArchiveStoreOwnershipError(
                    "the internal workspace ID does not match the requested ID"
                )
            return store
        if root.exists() and (not root.is_dir() or any(root.iterdir())):
            raise InternalArchiveStoreOwnershipError(
                "a new internal workspace must use an empty directory"
            )

        selected_id = (
            str(uuid4())
            if workspace_id is None
            else _canonical_uuid(workspace_id, "workspace_id")
        )
        selected_now = _timestamp(None if now is None else _datetime_text(now))
        root_created = not root.exists()
        raw_created = False
        database_created = False
        try:
            root.mkdir(parents=True, exist_ok=True)
            raw_root = root / "raw"
            raw_root.mkdir()
            raw_created = True
            with database_path.open("xb"):
                database_created = True
            with closing(sqlite3.connect(database_path, timeout=5.0)) as connection:
                connection.execute("PRAGMA foreign_keys = ON")
                connection.execute("BEGIN EXCLUSIVE")
                _create_schema(connection, selected_id, selected_now)
                connection.commit()
        except BaseException:
            if database_created:
                database_path.unlink(missing_ok=True)
            if raw_created:
                try:
                    (root / "raw").rmdir()
                except OSError:
                    pass
            if root_created:
                try:
                    root.rmdir()
                except OSError:
                    pass
            raise
        return cls.open(root, max_bytes=max_bytes)

    @classmethod
    def open(
        cls, workspace_root: Path, *, max_bytes: int = DEFAULT_MAX_BYTES
    ) -> InternalArchiveSourceStore:
        """Open an existing store and apply supported schema migrations."""
        return cls._open_existing(workspace_root, max_bytes=max_bytes, read_only=False)

    @classmethod
    def open_readonly(
        cls, workspace_root: Path, *, max_bytes: int = DEFAULT_MAX_BYTES
    ) -> InternalArchiveSourceStore:
        """Open the current schema for reads without creating or migrating it."""
        return cls._open_existing(workspace_root, max_bytes=max_bytes, read_only=True)

    @classmethod
    def _open_existing(
        cls,
        workspace_root: Path,
        *,
        max_bytes: int,
        read_only: bool,
    ) -> InternalArchiveSourceStore:
        _validate_max_bytes(max_bytes)
        try:
            root = Path(workspace_root).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise InternalArchiveStoreNotInitializedError(
                "the internal Archive workspace was not found"
            ) from error
        if not root.is_dir():
            raise InternalArchiveStoreNotInitializedError(
                "the internal Archive workspace was not found"
            )
        archive_database = root / "archive.sqlite3"
        if archive_database.exists() or archive_database.is_symlink():
            raise InternalArchiveStoreOwnershipError(
                "the path contains an AAArchive workspace database"
            )
        database_path = root / _DATABASE_NAME
        if not database_path.is_file() or database_path.is_symlink():
            raise InternalArchiveStoreNotInitializedError(
                "the internal Archive store was not initialized"
            )
        store = cls(root, max_bytes=max_bytes)
        store._read_only = read_only
        try:
            with closing(store._connect()) as connection:
                if not read_only:
                    _migrate_v1_to_v2(connection)
                    _migrate_v2_to_v3(connection)
                    _migrate_v3_to_v4(connection)
                _validate_schema(connection)
                row = connection.execute(
                    "SELECT workspace_id FROM workspace_metadata WHERE singleton = 1"
                ).fetchone()
                if row is None:
                    raise InternalArchiveStoreSchemaError(
                        "the internal workspace identity is missing"
                    )
                try:
                    store.workspace_id = _canonical_uuid(
                        str(row["workspace_id"]), "workspace_id"
                    )
                except ValueError as error:
                    raise InternalArchiveStoreSchemaError(
                        "the internal workspace identity is invalid"
                    ) from error
        except InternalArchiveStoreError:
            raise
        except sqlite3.DatabaseError as error:
            raise InternalArchiveStoreSchemaError(
                "the internal Archive database could not be opened"
            ) from error
        if not store.raw_root.is_dir() or store.raw_root.is_symlink():
            raise InternalArchiveStoreSchemaError(
                "the internal raw directory is missing"
            )
        return store

    @property
    def workspace_id(self) -> str:
        return self._workspace_id

    @workspace_id.setter
    def workspace_id(self, value: str) -> None:
        self._workspace_id = value

    def store_source_bytes(
        self,
        source_key: str,
        content: bytes,
        *,
        seed_kind: str = "unknown",
        created_at: str | None = None,
        provenance_json: str = "{}",
        archive_workspace_id: str | None = None,
        archive_project_uuid: str | None = None,
        archive_source_id: int | None = None,
        owner_project_uuid: str | None = None,
        import_name: str | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
        source_kind: Literal["local_file", "http"] = "local_file",
        requested_url: str | None = None,
        final_url: str | None = None,
        http_status: int | None = None,
        content_type: str | None = None,
    ) -> StoredSource:
        """Atomically save source bytes and their source/capture metadata."""
        _validate_source_key(source_key)
        if not isinstance(content, bytes):
            raise ValueError("content must be bytes")
        if len(content) > self.max_bytes:
            raise SourcePayloadTooLargeError(
                "source payload exceeds the configured limit"
            )
        if seed_kind not in _SEED_KINDS:
            raise ValueError("seed_kind is unsupported")
        if import_name is not None and (
            not isinstance(import_name, str) or not import_name or "\x00" in import_name
        ):
            raise ValueError("import_name must be non-empty text when provided")
        if source_kind == "local_file":
            if any(
                value is not None
                for value in (requested_url, final_url, http_status, content_type)
            ):
                raise ValueError("local_file captures cannot have HTTP metadata")
        elif source_kind == "http":
            if (
                import_name is not None
                or not isinstance(requested_url, str)
                or not requested_url
                or not isinstance(final_url, str)
                or not final_url
                or not isinstance(http_status, int)
                or isinstance(http_status, bool)
                or not 200 <= http_status < 300
            ):
                raise ValueError("HTTP captures require successful response metadata")
        else:
            raise ValueError("source_kind is unsupported")
        _validate_provenance(provenance_json)
        origin = _validate_archive_origin(
            archive_workspace_id, archive_project_uuid, archive_source_id
        )
        normalized_owner_project_uuid = (
            None
            if owner_project_uuid is None
            else _canonical_uuid(owner_project_uuid, "owner_project_uuid")
        )
        explicit_created_at = None if created_at is None else _timestamp(created_at)
        capture_default = _timestamp(None)
        selected_started_at = _timestamp(
            capture_default if started_at is None else started_at
        )
        selected_finished_at = _timestamp(
            capture_default if finished_at is None else finished_at
        )
        digest = hashlib.sha256(content).hexdigest()
        relative_path = (PurePosixPath("raw") / f"{digest}.bin").as_posix()
        identity_key = _source_identity_key(
            source_key, origin, normalized_owner_project_uuid
        )
        created_raw = False

        try:
            with closing(self._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                source_row = connection.execute(
                    "SELECT * FROM sources WHERE identity_key = ?", (identity_key,)
                ).fetchone()
                if source_row is None:
                    source_id = str(uuid4())
                    effective_created_at = explicit_created_at or capture_default
                    connection.execute(
                        """INSERT INTO sources (
                               source_id, identity_key, source_key, seed_kind,
                               created_at, provenance_json, archive_workspace_id,
                               archive_project_uuid, archive_source_id,
                               owner_project_uuid
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            source_id,
                            identity_key,
                            source_key,
                            seed_kind,
                            effective_created_at,
                            provenance_json,
                            *origin,
                            normalized_owner_project_uuid,
                        ),
                    )
                    source_row = connection.execute(
                        "SELECT * FROM sources WHERE source_id = ?", (source_id,)
                    ).fetchone()
                else:
                    _check_source_metadata(
                        source_row,
                        source_key=source_key,
                        seed_kind=seed_kind,
                        created_at=explicit_created_at,
                        provenance_json=provenance_json,
                        origin=origin,
                        owner_project_uuid=normalized_owner_project_uuid,
                    )
                if source_row is None:
                    raise InternalArchiveStoreSchemaError(
                        "source metadata could not be read after insertion"
                    )
                source = _source_from_row(source_row)

                artifact_row = connection.execute(
                    "SELECT * FROM raw_artifacts WHERE sha256 = ?", (digest,)
                ).fetchone()
                target_path = self.raw_root / f"{digest}.bin"
                if artifact_row is not None:
                    artifact = _artifact_from_row(artifact_row)
                    if (
                        artifact.size_bytes != len(content)
                        or artifact.relative_path != relative_path
                    ):
                        raise RawArtifactIntegrityError(
                            "raw artifact metadata conflicts with its content hash"
                        )
                    _read_verified_raw(target_path, digest, len(content))
                elif target_path.exists() or target_path.is_symlink():
                    _read_verified_raw(target_path, digest, len(content))
                    artifact = RawArtifact(
                        digest, len(content), relative_path, capture_default
                    )
                    connection.execute(
                        "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
                        (
                            artifact.sha256,
                            artifact.size_bytes,
                            artifact.relative_path,
                            artifact.created_at,
                        ),
                    )
                else:
                    created_raw = _write_raw_atomic(
                        self.raw_root, target_path, content, digest
                    )
                    artifact = RawArtifact(
                        digest, len(content), relative_path, capture_default
                    )
                    connection.execute(
                        "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
                        (
                            artifact.sha256,
                            artifact.size_bytes,
                            artifact.relative_path,
                            artifact.created_at,
                        ),
                    )

                capture_row = connection.execute(
                    "SELECT * FROM source_captures "
                    "WHERE source_id = ? AND artifact_sha256 = ?",
                    (source.source_id, digest),
                ).fetchone()
                reused = capture_row is not None
                if capture_row is None:
                    cursor = connection.execute(
                        """INSERT INTO source_captures (
                               source_id, source_kind, import_name, started_at,
                               finished_at, artifact_sha256, requested_url,
                               final_url, http_status, content_type
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            source.source_id,
                            source_kind,
                            import_name,
                            selected_started_at,
                            selected_finished_at,
                            digest,
                            requested_url,
                            final_url,
                            http_status,
                            content_type,
                        ),
                    )
                    capture_id = cursor.lastrowid
                    if capture_id is None:
                        raise InternalArchiveStoreSchemaError(
                            "source capture could not be inserted"
                        )
                    capture_row = connection.execute(
                        "SELECT * FROM source_captures WHERE capture_id = ?",
                        (capture_id,),
                    ).fetchone()
                elif capture_row["source_kind"] != source_kind or (
                    source_kind == "local_file"
                    and capture_row["import_name"] != import_name
                ):
                    raise SourceMetadataConflictError(
                        "a repeated source capture has different import metadata"
                    )
                if capture_row is None:
                    raise InternalArchiveStoreSchemaError(
                        "source capture could not be read after insertion"
                    )
                capture = _capture_from_row(capture_row, artifact)
                connection.commit()
                return StoredSource(source, capture, reused)
        except BaseException:
            if created_raw:
                self._remove_unreferenced_raw(digest)
            raise

    def read_raw(self, sha256: str) -> bytes:
        if not isinstance(sha256, str) or _SHA256.fullmatch(sha256) is None:
            raise RawArtifactIntegrityError("raw artifact hash is invalid")
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM raw_artifacts WHERE sha256 = ?", (sha256,)
            ).fetchone()
        if row is None:
            raise RawArtifactNotFoundError("raw artifact metadata was not found")
        artifact = _artifact_from_row(row)
        expected_path = (PurePosixPath("raw") / f"{sha256}.bin").as_posix()
        if artifact.relative_path != expected_path:
            raise RawArtifactIntegrityError("raw artifact path metadata is invalid")
        path = self.raw_root / f"{sha256}.bin"
        return _read_verified_raw(path, sha256, artifact.size_bytes)

    def _connect(self) -> sqlite3.Connection:
        mode = "ro" if self._read_only else "rw"
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode={mode}", uri=True, timeout=5.0
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _remove_unreferenced_raw(self, digest: str) -> None:
        try:
            with closing(self._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT 1 FROM raw_artifacts WHERE sha256 = ?", (digest,)
                ).fetchone()
                if row is not None:
                    connection.commit()
                    return
                path = self.raw_root / f"{digest}.bin"
                _read_verified_raw(path, digest, path.stat().st_size)
                path.unlink(missing_ok=True)
                connection.commit()
        except OSError, InternalArchiveStoreError, sqlite3.DatabaseError:
            return


def _read_verified_raw(path: Path, digest: str, expected_size: int) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise RawArtifactIntegrityError(
            f"raw artifact is missing or not a file: {digest}"
        )
    try:
        content = path.read_bytes()
        if len(content) != expected_size:
            raise RawArtifactIntegrityError(f"raw artifact size mismatch: {digest}")
    except OSError as error:
        raise RawArtifactIntegrityError(
            f"raw artifact cannot be read: {digest}"
        ) from error
    if hashlib.sha256(content).hexdigest() != digest:
        raise RawArtifactIntegrityError(f"raw artifact checksum mismatch: {digest}")
    return content


def _write_raw_atomic(
    raw_root: Path, target_path: Path, content: bytes, digest: str
) -> bool:
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".raw-", suffix=".tmp", dir=raw_root, delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
            _write_payload(temporary, content)
            temporary.flush()
            os.fsync(temporary.fileno())
        try:
            os.link(temporary_path, target_path)
            return True
        except FileExistsError:
            _read_verified_raw(target_path, digest, len(content))
            return False
    except RawArtifactIntegrityError:
        raise
    except OSError as error:
        raise RawArtifactIntegrityError("raw artifact could not be stored") from error
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _write_payload(file: _WritableBytes, content: bytes) -> None:
    file.write(content)
