"""Import and validate immutable AAArchive seed and fetch history."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Protocol
from uuid import uuid4

from novel_core._internal_archive_source_store_support import (
    _SEED_KINDS,
    InternalArchiveStoreSchemaError,
    LegacyFetchRecordInput,
    LegacySourceHistoryConflictError,
    LegacySourceHistoryImportResult,
    LegacySourceSeedInput,
    RawArtifactIntegrityError,
    RawArtifactNotFoundError,
    SourceMetadataConflictError,
    _canonical_uuid,
    _source_identity_key,
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MIGRATION_PROVENANCE = json.dumps(
    {"migration": "phase7-b1", "source": "legacy-source-seed"},
    ensure_ascii=False,
    separators=(",", ":"),
)


class _LegacyHistoryStore(Protocol):
    database_path: Path
    raw_root: Path

    @property
    def workspace_id(self) -> str: ...

    def _connect(self) -> sqlite3.Connection: ...


def import_legacy_source_history(
    store: _LegacyHistoryStore,
    *,
    backup_set_id: str,
    archive_project_uuid: str,
    source_database_sha256: str,
    source_seeds: Sequence[LegacySourceSeedInput],
    fetch_records: Sequence[LegacyFetchRecordInput],
    fetch_source_bindings: Mapping[int, int],
) -> LegacySourceHistoryImportResult:
    selected_backup_set = _canonical_uuid(backup_set_id, "backup_set_id")
    project_uuid = _canonical_uuid(archive_project_uuid, "archive_project_uuid")
    if _SHA256.fullmatch(source_database_sha256) is None:
        raise ValueError("source_database_sha256 must be lowercase SHA-256")
    seeds = tuple(source_seeds)
    fetches = tuple(fetch_records)
    bindings = _validate_bindings(fetch_source_bindings, fetches)
    _validate_unique_rows(seeds, fetches, project_uuid)
    binding_hash = hashlib.sha256(
        json.dumps(sorted(bindings.items()), separators=(",", ":")).encode("ascii")
    ).hexdigest()

    imported_seeds = 0
    reused_seeds = 0
    imported_fetches = 0
    reused_fetches = 0
    projected_captures = 0
    shared_captures = 0
    with closing(store._connect()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing_batch = connection.execute(
            """SELECT source_database_sha256, binding_sha256, seed_count,
                      fetch_count
               FROM legacy_source_history_batches
               WHERE archive_workspace_id = ? AND archive_project_uuid = ?
                 AND backup_set_id = ?""",
            (store.workspace_id, project_uuid, selected_backup_set),
        ).fetchone()
        expected_batch = (
            source_database_sha256,
            binding_hash,
            len(seeds),
            len(fetches),
        )
        if existing_batch is not None and tuple(existing_batch) != expected_batch:
            raise LegacySourceHistoryConflictError(
                "legacy source history backup identity has different content"
            )

        source_ids: dict[int, str] = {}
        for seed in seeds:
            seed_source_id, reused = _ensure_legacy_seed_source(
                connection,
                workspace_id=store.workspace_id,
                project_uuid=project_uuid,
                seed=seed,
            )
            source_ids[seed.id] = seed_source_id
            previous = connection.execute(
                """SELECT * FROM legacy_source_seeds
                   WHERE archive_workspace_id = ? AND project_id = ? AND id = ?""",
                (store.workspace_id, project_uuid, seed.id),
            ).fetchone()
            if previous is None:
                connection.execute(
                    """INSERT INTO legacy_source_seeds (
                           archive_workspace_id, project_id, id, backup_set_id,
                           source_row_sha256, url, kind, created_at, source_id
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        store.workspace_id,
                        project_uuid,
                        seed.id,
                        selected_backup_set,
                        seed.source_row_sha256,
                        seed.url,
                        seed.kind,
                        seed.created_at,
                        seed_source_id,
                    ),
                )
                imported_seeds += 1
            else:
                _check_seed_history_row(
                    previous,
                    seed,
                    workspace_id=store.workspace_id,
                    source_id=seed_source_id,
                )
                reused_seeds += 1
            if reused:
                # Source rows can predate this history import, but their metadata
                # remains the sole authority for the target source identity.
                _require_source_row(connection, seed_source_id)

        for fetch in fetches:
            _validate_fetch_row(fetch)
            source_id: str | None = None
            seed_id = bindings.get(fetch.id)
            if seed_id is not None:
                seed_source = source_ids.get(seed_id)
                if seed_source is None:
                    row = connection.execute(
                        """SELECT source_id FROM legacy_source_seeds
                           WHERE archive_workspace_id = ? AND project_id = ?
                             AND id = ?""",
                        (store.workspace_id, project_uuid, seed_id),
                    ).fetchone()
                    if row is None:
                        raise LegacySourceHistoryConflictError(
                            "legacy fetch binding does not resolve in this workspace"
                        )
                    seed_source = (
                        None if row["source_id"] is None else str(row["source_id"])
                    )
                if seed_source is None:
                    raise InternalArchiveStoreSchemaError(
                        "legacy seed source projection is missing"
                    )
                source_id = seed_source

            if fetch.status == "succeeded":
                _verify_existing_raw(store, connection, fetch.artifact_sha256)

            capture_id: int | None = None
            if source_id is not None and fetch.status == "succeeded":
                capture_id, created = _ensure_capture(
                    connection, source_id=source_id, fetch=fetch
                )
                if capture_id is not None:
                    if created:
                        projected_captures += 1
                    else:
                        shared_captures += 1

            previous = connection.execute(
                """SELECT * FROM legacy_fetch_records
                   WHERE archive_workspace_id = ? AND project_id = ? AND id = ?""",
                (store.workspace_id, project_uuid, fetch.id),
            ).fetchone()
            if previous is None:
                connection.execute(
                    """INSERT INTO legacy_fetch_records (
                           archive_workspace_id, project_id, id, backup_set_id,
                           source_row_sha256, source_kind, requested_url, final_url,
                           import_name, started_at, finished_at, http_status,
                           content_type, charset_hint, artifact_sha256, status,
                           error_kind, error_message, source_id, capture_id
                       ) VALUES (
                           ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                       )""",
                    (
                        store.workspace_id,
                        project_uuid,
                        fetch.id,
                        selected_backup_set,
                        fetch.source_row_sha256,
                        fetch.source_kind,
                        fetch.requested_url,
                        fetch.final_url,
                        fetch.import_name,
                        fetch.started_at,
                        fetch.finished_at,
                        fetch.http_status,
                        fetch.content_type,
                        fetch.charset_hint,
                        fetch.artifact_sha256,
                        fetch.status,
                        fetch.error_kind,
                        fetch.error_message,
                        source_id,
                        capture_id,
                    ),
                )
                imported_fetches += 1
            else:
                _check_fetch_history_row(
                    previous,
                    fetch,
                    workspace_id=store.workspace_id,
                    source_id=source_id,
                    capture_id=capture_id,
                )
                reused_fetches += 1

        if existing_batch is None:
            connection.execute(
                """INSERT INTO legacy_source_history_batches (
                       archive_workspace_id, archive_project_uuid, backup_set_id,
                       source_database_sha256, binding_sha256, seed_count,
                       fetch_count, created_at
                   ) VALUES (
                       ?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                   )""",
                (
                    store.workspace_id,
                    project_uuid,
                    selected_backup_set,
                    source_database_sha256,
                    binding_hash,
                    len(seeds),
                    len(fetches),
                ),
            )
        connection.commit()

    return LegacySourceHistoryImportResult(
        selected_backup_set,
        imported_seeds,
        reused_seeds,
        imported_fetches,
        reused_fetches,
        projected_captures,
        shared_captures,
    )


def _validate_bindings(
    bindings: Mapping[int, int], fetches: tuple[LegacyFetchRecordInput, ...]
) -> dict[int, int]:
    if not isinstance(bindings, Mapping):
        raise ValueError("fetch_source_bindings must be a mapping")
    known_fetch_ids = {fetch.id for fetch in fetches}
    result: dict[int, int] = {}
    for fetch_id, seed_id in bindings.items():
        if (
            not isinstance(fetch_id, int)
            or isinstance(fetch_id, bool)
            or fetch_id < 1
            or not isinstance(seed_id, int)
            or isinstance(seed_id, bool)
            or seed_id < 1
        ):
            raise ValueError("legacy source bindings require positive integer IDs")
        if fetch_id not in known_fetch_ids:
            raise LegacySourceHistoryConflictError(
                "legacy fetch binding does not resolve in this input"
            )
        result[fetch_id] = seed_id
    return result


def _validate_unique_rows(
    seeds: tuple[LegacySourceSeedInput, ...],
    fetches: tuple[LegacyFetchRecordInput, ...],
    project_uuid: str,
) -> None:
    for collection, label in ((seeds, "seed"), (fetches, "fetch")):
        ids: set[int] = set()
        for row in collection:
            if not isinstance(row.id, int) or isinstance(row.id, bool) or row.id < 1:
                raise ValueError(f"legacy {label} ID must be a positive integer")
            if row.id in ids:
                raise LegacySourceHistoryConflictError(
                    f"legacy {label} identity occurs more than once"
                )
            ids.add(row.id)
            if row.project_id != project_uuid:
                raise LegacySourceHistoryConflictError(
                    "legacy row project does not match the selected archive project"
                )
            if _SHA256.fullmatch(row.source_row_sha256) is None:
                raise ValueError("source_row_sha256 must be lowercase SHA-256")


def _ensure_legacy_seed_source(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    project_uuid: str,
    seed: LegacySourceSeedInput,
) -> tuple[str, bool]:
    if seed.kind not in _SEED_KINDS:
        raise LegacySourceHistoryConflictError(
            "legacy seed kind is not supported by the current source contract"
        )
    identity_key = _source_identity_key(seed.url, (workspace_id, project_uuid, seed.id))
    existing = connection.execute(
        "SELECT * FROM sources WHERE identity_key = ?", (identity_key,)
    ).fetchone()
    if existing is None:
        source_id = str(uuid4())
        connection.execute(
            """INSERT INTO sources (
                   source_id, identity_key, source_key, seed_kind, created_at,
                   provenance_json, archive_workspace_id, archive_project_uuid,
                   archive_source_id, owner_project_uuid
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
            (
                source_id,
                identity_key,
                seed.url,
                seed.kind,
                seed.created_at,
                _MIGRATION_PROVENANCE,
                workspace_id,
                project_uuid,
                seed.id,
            ),
        )
        return source_id, False
    source_id = str(existing["source_id"])
    expected_origin = (workspace_id, project_uuid, seed.id)
    actual_origin = (
        existing["archive_workspace_id"],
        existing["archive_project_uuid"],
        existing["archive_source_id"],
    )
    if (
        existing["source_key"] != seed.url
        or existing["seed_kind"] != seed.kind
        or existing["created_at"] != seed.created_at
        or existing["provenance_json"] != _MIGRATION_PROVENANCE
        or actual_origin != expected_origin
        or existing["owner_project_uuid"] is not None
    ):
        raise SourceMetadataConflictError(
            "a stable legacy seed source identity has different metadata"
        )
    return source_id, True


def _check_seed_history_row(
    existing: sqlite3.Row,
    seed: LegacySourceSeedInput,
    *,
    workspace_id: str,
    source_id: str,
) -> None:
    actual = (
        existing["archive_workspace_id"],
        existing["project_id"],
        existing["id"],
        existing["source_row_sha256"],
        existing["url"],
        existing["kind"],
        existing["created_at"],
        existing["source_id"],
    )
    expected = (
        workspace_id,
        seed.project_id,
        seed.id,
        seed.source_row_sha256,
        seed.url,
        seed.kind,
        seed.created_at,
        source_id,
    )
    if actual != expected:
        raise LegacySourceHistoryConflictError(
            "legacy seed identity has different source content or binding"
        )


def _validate_fetch_row(fetch: LegacyFetchRecordInput) -> None:
    if fetch.status == "succeeded":
        if (
            fetch.artifact_sha256 is None
            or fetch.error_kind is not None
            or fetch.error_message is not None
        ):
            raise LegacySourceHistoryConflictError(
                "successful legacy fetch fields do not satisfy the source contract"
            )
        if _SHA256.fullmatch(fetch.artifact_sha256) is None:
            raise ValueError("artifact_sha256 must be lowercase SHA-256")
    elif fetch.status == "failed":
        if fetch.artifact_sha256 is not None or fetch.error_kind is None:
            raise LegacySourceHistoryConflictError(
                "failed legacy fetch fields do not satisfy the source contract"
            )
    else:
        raise LegacySourceHistoryConflictError("legacy fetch status is unsupported")


def _verify_existing_raw(
    store: _LegacyHistoryStore,
    connection: sqlite3.Connection,
    digest: str | None,
) -> None:
    if digest is None:
        raise LegacySourceHistoryConflictError(
            "successful legacy fetch has no artifact hash"
        )
    row = connection.execute(
        "SELECT size_bytes, relative_path FROM raw_artifacts WHERE sha256 = ?",
        (digest,),
    ).fetchone()
    if row is None:
        raise RawArtifactNotFoundError("legacy fetch raw artifact was not projected")
    size_bytes = int(row["size_bytes"])
    relative_path = str(row["relative_path"])
    expected_relative_path = (PurePosixPath("raw") / f"{digest}.bin").as_posix()
    if size_bytes < 0 or relative_path != expected_relative_path:
        raise RawArtifactIntegrityError("legacy fetch raw metadata is inconsistent")
    path = store.raw_root / f"{digest}.bin"
    if path.is_symlink() or not path.is_file():
        raise RawArtifactIntegrityError("legacy fetch raw file is missing")
    try:
        content = path.read_bytes()
    except OSError as error:
        raise RawArtifactIntegrityError(
            "legacy fetch raw file is unreadable"
        ) from error
    if len(content) != size_bytes or hashlib.sha256(content).hexdigest() != digest:
        raise RawArtifactIntegrityError("legacy fetch raw content does not match")


def _ensure_capture(
    connection: sqlite3.Connection,
    *,
    source_id: str,
    fetch: LegacyFetchRecordInput,
) -> tuple[int | None, bool]:
    existing = connection.execute(
        """SELECT capture_id FROM source_captures
           WHERE source_id = ? AND artifact_sha256 = ?""",
        (source_id, fetch.artifact_sha256),
    ).fetchone()
    if existing is not None:
        return int(existing["capture_id"]), False
    if fetch.source_kind == "local_file":
        if fetch.http_status is not None or fetch.content_type is not None:
            return None, False
        requested_url = None
        final_url = None
        http_status = None
        content_type = None
    elif fetch.source_kind == "http":
        if (
            fetch.import_name is not None
            or fetch.requested_url is None
            or fetch.final_url is None
            or fetch.http_status is None
            or not 200 <= fetch.http_status <= 299
        ):
            return None, False
        requested_url = fetch.requested_url
        final_url = fetch.final_url
        http_status = fetch.http_status
        content_type = fetch.content_type
    else:
        return None, False
    cursor = connection.execute(
        """INSERT INTO source_captures (
               source_id, source_kind, import_name, started_at, finished_at,
               artifact_sha256, requested_url, final_url, http_status, content_type
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            source_id,
            fetch.source_kind,
            fetch.import_name,
            fetch.started_at,
            fetch.finished_at,
            fetch.artifact_sha256,
            requested_url,
            final_url,
            http_status,
            content_type,
        ),
    )
    if cursor.lastrowid is None:
        raise InternalArchiveStoreSchemaError("legacy capture could not be inserted")
    return int(cursor.lastrowid), True


def _check_fetch_history_row(
    existing: sqlite3.Row,
    fetch: LegacyFetchRecordInput,
    *,
    workspace_id: str,
    source_id: str | None,
    capture_id: int | None,
) -> None:
    actual = (
        existing["archive_workspace_id"],
        existing["project_id"],
        existing["id"],
        existing["source_row_sha256"],
        existing["source_kind"],
        existing["requested_url"],
        existing["final_url"],
        existing["import_name"],
        existing["started_at"],
        existing["finished_at"],
        existing["http_status"],
        existing["content_type"],
        existing["charset_hint"],
        existing["artifact_sha256"],
        existing["status"],
        existing["error_kind"],
        existing["error_message"],
        existing["source_id"],
        existing["capture_id"],
    )
    expected = (
        workspace_id,
        fetch.project_id,
        fetch.id,
        fetch.source_row_sha256,
        fetch.source_kind,
        fetch.requested_url,
        fetch.final_url,
        fetch.import_name,
        fetch.started_at,
        fetch.finished_at,
        fetch.http_status,
        fetch.content_type,
        fetch.charset_hint,
        fetch.artifact_sha256,
        fetch.status,
        fetch.error_kind,
        fetch.error_message,
        source_id,
        capture_id,
    )
    if actual != expected:
        raise LegacySourceHistoryConflictError(
            "legacy fetch identity has different source content or binding"
        )


def _require_source_row(connection: sqlite3.Connection, source_id: str) -> None:
    if (
        connection.execute(
            "SELECT 1 FROM sources WHERE source_id = ?", (source_id,)
        ).fetchone()
        is None
    ):
        raise InternalArchiveStoreSchemaError("legacy seed target source is missing")
