"""Project-scoped, bounded read operations for the internal Archive source store."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from novel_core._internal_archive_source_store_support import (
    InternalArchiveSource,
    InternalArchiveStoreSchemaError,
    RawArtifact,
    SourceCapture,
    SourceCaptureRecord,
    _artifact_from_row,
    _canonical_uuid,
    _capture_from_row,
    _source_from_row,
)

_MAX_PAGE_SIZE = 100


class _InternalArchiveSourceStoreReader:
    """Read source metadata through the store's existing connection policy."""

    def _connect(self) -> sqlite3.Connection:
        raise NotImplementedError

    def get_source(
        self, source_id: str, *, owner_project_uuid: str | None = None
    ) -> InternalArchiveSource | None:
        canonical_id = _canonical_uuid(source_id, "source_id")
        canonical_owner = (
            None
            if owner_project_uuid is None
            else _canonical_uuid(owner_project_uuid, "owner_project_uuid")
        )
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM sources WHERE source_id = ?", (canonical_id,)
            ).fetchone()
        if row is None:
            return None
        source = _source_from_row(row)
        if canonical_owner is not None and source.owner_project_uuid != canonical_owner:
            return None
        return source

    def list_sources(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        owner_project_uuid: str | None = None,
    ) -> tuple[int, tuple[InternalArchiveSource, ...]]:
        """Return a bounded page of sources in stable creation order."""
        _validate_page(limit, offset)
        canonical_owner = (
            None
            if owner_project_uuid is None
            else _canonical_uuid(owner_project_uuid, "owner_project_uuid")
        )
        where = " WHERE owner_project_uuid = ?" if canonical_owner else ""
        parameters: tuple[object, ...] = (
            () if canonical_owner is None else (canonical_owner,)
        )
        with closing(self._connect()) as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) FROM sources" + where, parameters
            ).fetchone()
            rows = connection.execute(
                "SELECT * FROM sources"
                + where
                + " ORDER BY created_at, source_id LIMIT ? OFFSET ?",
                (*parameters, limit, offset),
            ).fetchall()
        return (
            0 if total_row is None else int(total_row[0]),
            tuple(_source_from_row(row) for row in rows),
        )

    def list_captures(
        self,
        *,
        source_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
        owner_project_uuid: str | None = None,
    ) -> tuple[int, tuple[SourceCaptureRecord, ...]]:
        """Return bounded capture history, optionally for one source identity."""
        _validate_page(limit, offset)
        canonical_id = (
            None if source_id is None else _canonical_uuid(source_id, "source_id")
        )
        canonical_owner = (
            None
            if owner_project_uuid is None
            else _canonical_uuid(owner_project_uuid, "owner_project_uuid")
        )
        clauses: list[str] = []
        parameters_list: list[object] = []
        if canonical_id is not None:
            clauses.append("c.source_id = ?")
            parameters_list.append(canonical_id)
        if canonical_owner is not None:
            clauses.append("s.owner_project_uuid = ?")
            parameters_list.append(canonical_owner)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        parameters = tuple(parameters_list)
        with closing(self._connect()) as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) FROM source_captures AS c "
                "JOIN sources AS s ON s.source_id = c.source_id" + where,
                parameters,
            ).fetchone()
            rows = connection.execute(
                """SELECT c.*, s.source_key, s.seed_kind,
                          s.created_at AS source_created_at,
                          s.provenance_json, s.archive_workspace_id,
                          s.archive_project_uuid, s.archive_source_id,
                          s.owner_project_uuid,
                          a.size_bytes, a.relative_path,
                          a.created_at AS artifact_created_at
                   FROM source_captures AS c
                   JOIN sources AS s ON s.source_id = c.source_id
                   JOIN raw_artifacts AS a ON a.sha256 = c.artifact_sha256"""
                + where
                + " ORDER BY c.capture_id LIMIT ? OFFSET ?",
                (*parameters, limit, offset),
            ).fetchall()
        items: list[SourceCaptureRecord] = []
        for row in rows:
            source = InternalArchiveSource(
                str(row["source_id"]),
                str(row["source_key"]),
                str(row["seed_kind"]),
                str(row["source_created_at"]),
                str(row["provenance_json"]),
                None
                if row["archive_workspace_id"] is None
                else str(row["archive_workspace_id"]),
                None
                if row["archive_project_uuid"] is None
                else str(row["archive_project_uuid"]),
                None
                if row["archive_source_id"] is None
                else int(row["archive_source_id"]),
                None
                if row["owner_project_uuid"] is None
                else str(row["owner_project_uuid"]),
            )
            artifact = RawArtifact(
                str(row["artifact_sha256"]),
                int(row["size_bytes"]),
                str(row["relative_path"]),
                str(row["artifact_created_at"]),
            )
            capture = SourceCapture(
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
            items.append(SourceCaptureRecord(source, capture))
        return (0 if total_row is None else int(total_row[0]), tuple(items))

    def get_capture(
        self, capture_id: int, *, owner_project_uuid: str | None = None
    ) -> SourceCaptureRecord | None:
        """Read one capture after validating its project owner, without mutation."""
        if (
            not isinstance(capture_id, int)
            or isinstance(capture_id, bool)
            or capture_id < 1
        ):
            raise ValueError("capture_id must be a positive integer")
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            capture_row = connection.execute(
                "SELECT * FROM source_captures WHERE capture_id = ?", (capture_id,)
            ).fetchone()
            if capture_row is None:
                return None
            source_row = connection.execute(
                "SELECT * FROM sources WHERE source_id = ?", (capture_row["source_id"],)
            ).fetchone()
            artifact_row = connection.execute(
                "SELECT * FROM raw_artifacts WHERE sha256 = ?",
                (capture_row["artifact_sha256"],),
            ).fetchone()
        if source_row is None or artifact_row is None:
            raise InternalArchiveStoreSchemaError(
                "source capture metadata is incomplete"
            )
        source = _source_from_row(source_row)
        if (
            owner_project_uuid is not None
            and source.owner_project_uuid
            != _canonical_uuid(owner_project_uuid, "owner_project_uuid")
        ):
            return None
        artifact = _artifact_from_row(artifact_row)
        capture = _capture_from_row(capture_row, artifact)
        return SourceCaptureRecord(source, capture)


def _validate_page(limit: int, offset: int) -> None:
    if (
        not isinstance(limit, int)
        or isinstance(limit, bool)
        or not 1 <= limit <= _MAX_PAGE_SIZE
    ):
        raise ValueError(f"limit must be between 1 and {_MAX_PAGE_SIZE}")
    if (
        not isinstance(offset, int)
        or isinstance(offset, bool)
        or not 0 <= offset <= 1_000_000
    ):
        raise ValueError("offset must be between 0 and 1000000")
