"""Schema, records, and metadata validation for the internal Archive store."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from novel_core._internal_archive_source_history_schema import (
    create_legacy_source_history_schema,
    legacy_source_history_schema_is_valid,
)

DEFAULT_MAX_BYTES = 32 * 1024 * 1024
_SCHEMA_VERSION = 4
_SEED_KINDS = frozenset(
    {"aggregator_index", "aggregator_article", "board_index", "thread", "unknown"}
)


class InternalArchiveStoreError(RuntimeError):
    """Base error for the independently owned internal Archive store."""


class InternalArchiveStoreNotInitializedError(InternalArchiveStoreError):
    """Raised when an existing internal store is required but not present."""


class InternalArchiveStoreOwnershipError(InternalArchiveStoreError):
    """Raised when a path already contains data owned by another workspace."""


class InternalArchiveStoreSchemaError(InternalArchiveStoreError):
    """Raised when the internal store schema is unsupported or incomplete."""


class SourceMetadataConflictError(InternalArchiveStoreError):
    """Raised when a stable source identity is reused with different metadata."""


class LegacySourceHistoryConflictError(SourceMetadataConflictError):
    """Raised when an immutable legacy row identity changes its content or binding."""


class RawArtifactIntegrityError(InternalArchiveStoreError):
    """Raised when a content-addressed raw artifact is missing or inconsistent."""


class RawArtifactNotFoundError(RawArtifactIntegrityError):
    """Raised when an artifact hash has no metadata row in this store."""


class SourcePayloadTooLargeError(InternalArchiveStoreError):
    """Raised when a local fixture exceeds the configured input size limit."""


@dataclass(frozen=True, slots=True)
class InternalArchiveSource:
    source_id: str
    source_key: str
    seed_kind: str
    created_at: str
    provenance_json: str
    archive_workspace_id: str | None
    archive_project_uuid: str | None
    archive_source_id: int | None
    owner_project_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class RawArtifact:
    sha256: str
    size_bytes: int
    relative_path: str
    created_at: str


@dataclass(frozen=True, slots=True)
class SourceCapture:
    capture_id: int
    source_id: str
    source_kind: str
    import_name: str | None
    started_at: str
    finished_at: str
    artifact: RawArtifact
    requested_url: str | None = None
    final_url: str | None = None
    http_status: int | None = None
    content_type: str | None = None


@dataclass(frozen=True, slots=True)
class StoredSource:
    source: InternalArchiveSource
    capture: SourceCapture
    reused: bool


@dataclass(frozen=True, slots=True)
class SourceCaptureRecord:
    source: InternalArchiveSource
    capture: SourceCapture


@dataclass(frozen=True, slots=True)
class LegacySourceSeedInput:
    id: int
    project_id: str
    url: str
    kind: str
    created_at: str
    source_row_sha256: str


@dataclass(frozen=True, slots=True)
class LegacyFetchRecordInput:
    id: int
    project_id: str
    source_kind: str
    requested_url: str | None
    final_url: str | None
    import_name: str | None
    started_at: str
    finished_at: str
    http_status: int | None
    content_type: str | None
    charset_hint: str | None
    artifact_sha256: str | None
    status: str
    error_kind: str | None
    error_message: str | None
    source_row_sha256: str


@dataclass(frozen=True, slots=True)
class LegacySourceSeedRecord:
    archive_workspace_id: str
    backup_set_id: str
    source_row_sha256: str
    id: int
    project_id: str
    url: str
    kind: str
    created_at: str
    source_id: str | None


@dataclass(frozen=True, slots=True)
class LegacyFetchRecord:
    archive_workspace_id: str
    backup_set_id: str
    source_row_sha256: str
    id: int
    project_id: str
    source_kind: str
    requested_url: str | None
    final_url: str | None
    import_name: str | None
    started_at: str
    finished_at: str
    http_status: int | None
    content_type: str | None
    charset_hint: str | None
    artifact_sha256: str | None
    status: str
    error_kind: str | None
    error_message: str | None
    source_id: str | None
    capture_id: int | None


@dataclass(frozen=True, slots=True)
class LegacySourceHistoryImportResult:
    backup_set_id: str
    imported_seed_count: int
    reused_seed_count: int
    imported_fetch_count: int
    reused_fetch_count: int
    projected_capture_count: int
    shared_capture_count: int


def _create_schema(
    connection: sqlite3.Connection, workspace_id: str, created_at: str
) -> None:
    connection.execute(
        """CREATE TABLE workspace_metadata (
               singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
               workspace_id TEXT NOT NULL,
               created_at TEXT NOT NULL
           )"""
    )
    connection.execute(
        "INSERT INTO workspace_metadata VALUES (1, ?, ?)",
        (workspace_id, created_at),
    )
    connection.execute(
        """CREATE TABLE sources (
               source_id TEXT PRIMARY KEY,
               identity_key TEXT NOT NULL UNIQUE,
               source_key TEXT NOT NULL,
               seed_kind TEXT NOT NULL CHECK (seed_kind IN (
                   'aggregator_index', 'aggregator_article', 'board_index',
                   'thread', 'unknown'
               )),
               created_at TEXT NOT NULL,
               provenance_json TEXT NOT NULL,
               archive_workspace_id TEXT,
               archive_project_uuid TEXT,
               archive_source_id INTEGER,
               owner_project_uuid TEXT,
               CHECK (
                   (archive_workspace_id IS NULL AND archive_project_uuid IS NULL
                    AND archive_source_id IS NULL)
                   OR (archive_workspace_id IS NOT NULL
                       AND archive_project_uuid IS NOT NULL
                       AND archive_source_id > 0)
               ),
               UNIQUE (archive_workspace_id, archive_project_uuid, archive_source_id)
           )"""
    )
    connection.execute(
        """CREATE TABLE raw_artifacts (
               sha256 TEXT PRIMARY KEY CHECK (
                   length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'
               ),
               size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
               relative_path TEXT NOT NULL UNIQUE,
               created_at TEXT NOT NULL
           )"""
    )
    _create_source_captures(connection)
    create_legacy_source_history_schema(connection)
    connection.execute("PRAGMA user_version = 4")


def _create_source_captures(connection: sqlite3.Connection) -> None:
    connection.execute(
        """CREATE TABLE source_captures (
               capture_id INTEGER PRIMARY KEY,
               source_id TEXT NOT NULL REFERENCES sources(source_id),
               source_kind TEXT NOT NULL CHECK (
                   source_kind IN ('local_file', 'http')
               ),
               import_name TEXT,
               started_at TEXT NOT NULL,
               finished_at TEXT NOT NULL,
               artifact_sha256 TEXT NOT NULL REFERENCES raw_artifacts(sha256),
               requested_url TEXT,
               final_url TEXT,
               http_status INTEGER,
               content_type TEXT,
               CHECK (
                   (source_kind = 'local_file' AND requested_url IS NULL
                    AND final_url IS NULL AND http_status IS NULL
                    AND content_type IS NULL)
                   OR (source_kind = 'http' AND import_name IS NULL
                       AND requested_url IS NOT NULL AND final_url IS NOT NULL
                       AND http_status IS NOT NULL
                       AND http_status BETWEEN 200 AND 299)
               ),
               UNIQUE (source_id, artifact_sha256)
           )"""
    )


def _migrate_v3_to_v4(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None or version[0] != 3:
        return
    connection.execute("BEGIN EXCLUSIVE")
    create_legacy_source_history_schema(connection)
    connection.execute("PRAGMA user_version = 4")
    connection.commit()


def _migrate_v1_to_v2(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None or version[0] != 1:
        return
    old_columns = {
        "capture_id",
        "source_id",
        "source_kind",
        "import_name",
        "started_at",
        "finished_at",
        "artifact_sha256",
    }
    actual_columns = {
        str(row["name"])
        for row in connection.execute("PRAGMA table_info(source_captures)")
    }
    if actual_columns != old_columns:
        raise InternalArchiveStoreSchemaError(
            "internal Archive v1 captures are unsupported"
        )
    connection.execute("BEGIN EXCLUSIVE")
    connection.execute("ALTER TABLE source_captures RENAME TO source_captures_v1")
    _create_source_captures(connection)
    connection.execute(
        """INSERT INTO source_captures (
               capture_id, source_id, source_kind, import_name, started_at,
               finished_at, artifact_sha256
           ) SELECT capture_id, source_id, source_kind, import_name, started_at,
                    finished_at, artifact_sha256
             FROM source_captures_v1"""
    )
    connection.execute("DROP TABLE source_captures_v1")
    connection.execute("PRAGMA user_version = 2")
    connection.commit()


def _migrate_v2_to_v3(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None or version[0] != 2:
        return
    actual_columns = {
        str(row["name"]) for row in connection.execute("PRAGMA table_info(sources)")
    }
    expected_columns = {
        "source_id",
        "identity_key",
        "source_key",
        "seed_kind",
        "created_at",
        "provenance_json",
        "archive_workspace_id",
        "archive_project_uuid",
        "archive_source_id",
    }
    if actual_columns != expected_columns:
        raise InternalArchiveStoreSchemaError(
            "internal Archive v2 sources are unsupported"
        )
    connection.execute("BEGIN EXCLUSIVE")
    connection.execute("ALTER TABLE sources ADD COLUMN owner_project_uuid TEXT")
    connection.execute("PRAGMA user_version = 3")
    connection.commit()


def _validate_schema(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None or version[0] != _SCHEMA_VERSION:
        raise InternalArchiveStoreSchemaError("internal Archive schema is unsupported")
    expected = {
        "workspace_metadata",
        "sources",
        "raw_artifacts",
        "source_captures",
        "legacy_source_history_batches",
        "legacy_source_seeds",
        "legacy_fetch_records",
    }
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    if {str(row["name"]) for row in rows} != expected:
        raise InternalArchiveStoreSchemaError("internal Archive tables are unsupported")
    columns = {
        "workspace_metadata": {"singleton", "workspace_id", "created_at"},
        "sources": {
            "source_id",
            "identity_key",
            "source_key",
            "seed_kind",
            "created_at",
            "provenance_json",
            "archive_workspace_id",
            "archive_project_uuid",
            "archive_source_id",
            "owner_project_uuid",
        },
        "raw_artifacts": {"sha256", "size_bytes", "relative_path", "created_at"},
        "source_captures": {
            "capture_id",
            "source_id",
            "source_kind",
            "import_name",
            "started_at",
            "finished_at",
            "artifact_sha256",
            "requested_url",
            "final_url",
            "http_status",
            "content_type",
        },
    }
    for table, expected_columns in columns.items():
        actual_columns = {
            str(row["name"])
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if actual_columns != expected_columns:
            raise InternalArchiveStoreSchemaError(
                f"internal Archive table {table} is unsupported"
            )
    if not legacy_source_history_schema_is_valid(connection):
        raise InternalArchiveStoreSchemaError(
            "internal legacy source history is not immutable"
        )


def _source_identity_key(
    source_key: str,
    origin: tuple[str | None, str | None, int | None],
    owner_project_uuid: str | None = None,
) -> str:
    workspace_id, project_uuid, source_id = origin
    if workspace_id is None or project_uuid is None or source_id is None:
        identity = f"local:{source_key}"
    else:
        identity = f"archive:{workspace_id}:{project_uuid}:{source_id}"
    if owner_project_uuid is None:
        return identity
    return f"owner:{owner_project_uuid}:{identity}"


def _validate_archive_origin(
    workspace_id: str | None, project_uuid: str | None, source_id: int | None
) -> tuple[str | None, str | None, int | None]:
    values = (workspace_id, project_uuid, source_id)
    if all(value is None for value in values):
        return values
    if workspace_id is None or project_uuid is None or source_id is None:
        raise ValueError("Archive source provenance requires all three identity fields")
    if not isinstance(source_id, int) or isinstance(source_id, bool) or source_id < 1:
        raise ValueError("archive_source_id must be a positive integer")
    return (
        _canonical_uuid(workspace_id, "archive_workspace_id"),
        _canonical_uuid(project_uuid, "archive_project_uuid"),
        source_id,
    )


def _check_source_metadata(
    row: sqlite3.Row,
    *,
    source_key: str,
    seed_kind: str,
    created_at: str | None,
    provenance_json: str,
    origin: tuple[str | None, str | None, int | None],
    owner_project_uuid: str | None,
) -> None:
    actual_origin = (
        row["archive_workspace_id"],
        row["archive_project_uuid"],
        row["archive_source_id"],
    )
    if (
        row["source_key"] != source_key
        or row["seed_kind"] != seed_kind
        or (created_at is not None and row["created_at"] != created_at)
        or row["provenance_json"] != provenance_json
        or actual_origin != origin
        or row["owner_project_uuid"] != owner_project_uuid
    ):
        raise SourceMetadataConflictError(
            "a stable source identity has different metadata"
        )


def _source_from_row(row: sqlite3.Row) -> InternalArchiveSource:
    return InternalArchiveSource(
        str(row["source_id"]),
        str(row["source_key"]),
        str(row["seed_kind"]),
        str(row["created_at"]),
        str(row["provenance_json"]),
        None
        if row["archive_workspace_id"] is None
        else str(row["archive_workspace_id"]),
        None
        if row["archive_project_uuid"] is None
        else str(row["archive_project_uuid"]),
        None if row["archive_source_id"] is None else int(row["archive_source_id"]),
        None if row["owner_project_uuid"] is None else str(row["owner_project_uuid"]),
    )


def _artifact_from_row(row: sqlite3.Row) -> RawArtifact:
    return RawArtifact(
        str(row["sha256"]),
        int(row["size_bytes"]),
        str(row["relative_path"]),
        str(row["created_at"]),
    )


def _capture_from_row(row: sqlite3.Row, artifact: RawArtifact) -> SourceCapture:
    return SourceCapture(
        int(row["capture_id"]),
        str(row["source_id"]),
        str(row["source_kind"]),
        None if row["import_name"] is None else str(row["import_name"]),
        str(row["started_at"]),
        str(row["finished_at"]),
        artifact,
        None if row["requested_url"] is None else str(row["requested_url"]),
        None if row["final_url"] is None else str(row["final_url"]),
        None if row["http_status"] is None else int(row["http_status"]),
        None if row["content_type"] is None else str(row["content_type"]),
    )


def _validate_max_bytes(max_bytes: int) -> None:
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes < 0:
        raise ValueError("max_bytes must be a non-negative integer")


def _validate_source_key(source_key: str) -> None:
    if (
        not isinstance(source_key, str)
        or not source_key.strip()
        or "\x00" in source_key
    ):
        raise ValueError("source_key must be non-empty text")


def _validate_provenance(provenance_json: str) -> None:
    if not isinstance(provenance_json, str):
        raise ValueError("provenance_json must be JSON text")
    try:
        value = json.loads(provenance_json)
    except json.JSONDecodeError as error:
        raise ValueError("provenance_json must contain a JSON object") from error
    if not isinstance(value, dict):
        raise ValueError("provenance_json must contain a JSON object")


def _canonical_uuid(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a canonical UUID")
    try:
        canonical = str(UUID(value))
    except ValueError as error:
        raise ValueError(f"{field_name} must be a canonical UUID") from error
    if canonical != value:
        raise ValueError(f"{field_name} must be a canonical UUID")
    return canonical


def _timestamp(value: str | None) -> str:
    if value is None:
        return datetime.now(UTC).isoformat(timespec="seconds")
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("timestamp must be non-empty ISO 8601 text")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("timestamp must be ISO 8601 text") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return value


def _datetime_text(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return value.astimezone(UTC).isoformat(timespec="seconds")
