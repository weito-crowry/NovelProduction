"""Versioned, parse-only SQLite persistence for internal Archive observations."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from novel_core._internal_archive_post_parse_models import (
    ParseResultStatus,
    PostParseObservationPage,
    PostParseRunPage,
    PostParseRunRecord,
    PostParseRunResult,
    PostParseStoreNotInitializedError,
    PostParseStoreOwnershipError,
    PostParseStoreSchemaError,
)
from novel_core._internal_archive_post_parse_store_support import (
    _DATABASE_NAME,
    _article_observation,
    _body_state,
    _create_schema,
    _optional_int,
    _optional_string,
    _page_metadata_json,
    _run_record,
    _same_run_input,
    _thread_identity,
    _validate_schema,
)
from novel_core.internal_archive_parsing.models import (
    Diagnostic,
    DiagnosticSeverity,
    ParsePage,
    PostBodyState,
    PostObservation,
    PostReference,
    SourceLinkCandidate,
)
from novel_core.internal_archive_source_store import InternalArchiveSourceStore

_RUN_SCOPE_SCAN_CHUNK_SIZE = 100


class InternalArchivePostParseStore:
    """Persist successful and partial post parse results in a sibling database."""

    def __init__(self, workspace_root: Path, workspace_id: str) -> None:
        self.root = workspace_root
        self.database_path = workspace_root / _DATABASE_NAME
        self.workspace_id = workspace_id

    @classmethod
    def initialize(cls, workspace_root: Path) -> InternalArchivePostParseStore:
        """Explicitly create the analysis-only database in an existing B1 workspace."""
        source_store = InternalArchiveSourceStore.open(workspace_root)
        root = source_store.root
        database_path = root / _DATABASE_NAME
        if database_path.exists() or database_path.is_symlink():
            return cls.open(root)

        created = False
        try:
            with database_path.open("xb"):
                created = True
            store = cls(root, source_store.workspace_id)
            with closing(store._connect()) as connection:
                connection.execute("PRAGMA foreign_keys = ON")
                connection.execute("BEGIN EXCLUSIVE")
                _create_schema(connection, source_store.workspace_id)
                connection.commit()
        except BaseException:
            if created:
                database_path.unlink(missing_ok=True)
            raise
        return cls.open(root)

    @classmethod
    def open(cls, workspace_root: Path) -> InternalArchivePostParseStore:
        """Open an initialized parse database without creating one."""
        source_store = InternalArchiveSourceStore.open_readonly(workspace_root)
        root = source_store.root
        database_path = root / _DATABASE_NAME
        if not database_path.is_file() or database_path.is_symlink():
            raise PostParseStoreNotInitializedError(
                "the internal Archive post parse store was not initialized"
            )
        store = cls(root, source_store.workspace_id)
        try:
            with closing(store._connect_readonly()) as connection:
                row = connection.execute(
                    "SELECT workspace_id FROM parse_workspace_metadata "
                    "WHERE singleton = 1"
                ).fetchone()
                if row is None or str(row["workspace_id"]) != store.workspace_id:
                    raise PostParseStoreOwnershipError(
                        "the parse store belongs to a different internal workspace"
                    )
                _validate_schema(connection)
        except PostParseStoreOwnershipError, PostParseStoreSchemaError:
            raise
        except sqlite3.DatabaseError as error:
            raise PostParseStoreSchemaError(
                "the internal Archive post parse database could not be opened"
            ) from error
        return store

    def save_result(
        self,
        *,
        run_id: str,
        capture_id: int,
        raw_sha256: str,
        seed_kind: str,
        source_url: str,
        requested_url: str | None,
        final_url: str | None,
        parser_id: str,
        parser_version: str,
        settings_json: str,
        encoding: str,
        encoding_source: str,
        page: ParsePage,
    ) -> PostParseRunResult:
        """Write the immutable run, posts, references, and warnings atomically."""
        if page.status not in {"succeeded", "partial"}:
            raise ValueError("only successful or partial parse pages can be saved")
        result_status: ParseResultStatus = (
            "empty"
            if not page.posts and page.status == "succeeded"
            else cast(ParseResultStatus, page.status)
        )
        created_at = datetime.now(UTC).isoformat(timespec="seconds")
        page_metadata = _page_metadata_json(page)
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM parse_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if existing is not None:
                existing_record = _run_record(existing)
                if not _same_run_input(
                    existing_record,
                    capture_id=capture_id,
                    raw_sha256=raw_sha256,
                    seed_kind=seed_kind,
                    source_url=source_url,
                    requested_url=requested_url,
                    final_url=final_url,
                    parser_id=parser_id,
                    parser_version=parser_version,
                    settings_json=settings_json,
                    page_kind=page.page_kind,
                    encoding=encoding,
                    encoding_source=encoding_source,
                ):
                    connection.rollback()
                    raise PostParseStoreSchemaError("parse run identity collided")
                result = self._read_run(connection, existing_record, reused=True)
                connection.commit()
                return result

            try:
                connection.execute(
                    """INSERT INTO parse_runs (
                           run_id, workspace_id, capture_id, raw_sha256, seed_kind,
                           source_url, requested_url, final_url, parser_id,
                           parser_version, settings_json, page_kind, title, encoding,
                           encoding_source, parser_status, status, record_count,
                           page_metadata_json, created_at
                       ) VALUES (
                           ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                       )""",
                    (
                        run_id,
                        self.workspace_id,
                        capture_id,
                        raw_sha256,
                        seed_kind,
                        source_url,
                        requested_url,
                        final_url,
                        parser_id,
                        parser_version,
                        settings_json,
                        page.page_kind,
                        page.title,
                        encoding,
                        encoding_source,
                        page.status,
                        result_status,
                        len(page.posts),
                        page_metadata,
                        created_at,
                    ),
                )
                for post in page.posts:
                    self._insert_post(connection, run_id, post)
                for ordinal, diagnostic in enumerate(page.diagnostics, start=1):
                    connection.execute(
                        """INSERT INTO parse_diagnostics (
                               run_id, ordinal, code, severity, reference, message
                           ) VALUES (?, ?, ?, ?, ?, ?)""",
                        (
                            run_id,
                            ordinal,
                            diagnostic.code,
                            diagnostic.severity,
                            diagnostic.reference,
                            diagnostic.message,
                        ),
                    )
                for link in page.source_links:
                    connection.execute(
                        """INSERT INTO parse_source_links (
                               run_id, owner_kind, owner_ordinal, ordinal, url,
                               purpose, display_text, target_number
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            run_id,
                            link.owner_kind,
                            link.owner_ordinal,
                            link.ordinal,
                            link.url,
                            link.purpose,
                            link.display_text,
                            link.target_number,
                        ),
                    )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        stored = self.get_run(run_id)
        if stored is None:
            raise PostParseStoreSchemaError("saved parse run could not be read back")
        return PostParseRunResult(stored.record, stored.page, False)

    def get_run(self, run_id: str) -> PostParseRunResult | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM parse_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            return (
                None
                if row is None
                else self._read_run(connection, _run_record(row), False)
            )

    def list_runs(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        owner_project_uuid: str | None = None,
    ) -> tuple[int, tuple[PostParseRunRecord, ...]]:
        _validate_page(limit, offset)
        with closing(self._connect_readonly()) as connection:
            connection.execute("BEGIN")
            if owner_project_uuid is None:
                total_row = connection.execute(
                    "SELECT COUNT(*) FROM parse_runs"
                ).fetchone()
                rows = connection.execute(
                    "SELECT * FROM parse_runs ORDER BY created_at DESC, run_id "
                    "LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
                return (
                    0 if total_row is None else int(total_row[0]),
                    tuple(_run_record(row) for row in rows),
                )

            source_store = InternalArchiveSourceStore.open_readonly(self.root)
            cursor = connection.execute(
                "SELECT * FROM parse_runs ORDER BY created_at DESC, run_id"
            )
            total = 0
            selected: list[PostParseRunRecord] = []
            stop = offset + limit
            while rows := cursor.fetchmany(_RUN_SCOPE_SCAN_CHUNK_SIZE):
                capture_ids = {int(row["capture_id"]) for row in rows}
                owned_capture_ids = {
                    capture_id
                    for capture_id in capture_ids
                    if source_store.get_capture(
                        capture_id, owner_project_uuid=owner_project_uuid
                    )
                    is not None
                }
                for row in rows:
                    if int(row["capture_id"]) not in owned_capture_ids:
                        continue
                    if offset <= total < stop:
                        selected.append(_run_record(row))
                    total += 1
        return total, tuple(selected)

    def get_run_page(
        self,
        run_id: str,
        *,
        limit: int = 100,
        offset: int = 0,
        body_offset: int = 0,
        body_chars: int = 1000,
        owner_project_uuid: str | None = None,
    ) -> PostParseRunPage | None:
        """Read one bounded post page with at most 1000 characters per body."""
        _validate_page(limit, offset)
        if (
            not isinstance(body_offset, int)
            or isinstance(body_offset, bool)
            or body_offset < 0
        ):
            raise ValueError("body_offset must be a non-negative integer")
        if (
            not isinstance(body_chars, int)
            or isinstance(body_chars, bool)
            or not 0 <= body_chars <= 1000
        ):
            raise ValueError("body_chars must be between 0 and 1000")
        source_store = (
            None
            if owner_project_uuid is None
            else InternalArchiveSourceStore.open_readonly(self.root)
        )
        with closing(self._connect_readonly()) as connection:
            connection.execute("BEGIN")
            run_row = connection.execute(
                "SELECT * FROM parse_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if run_row is None:
                return None
            record = _run_record(run_row)
            if (
                source_store is not None
                and source_store.get_capture(
                    record.capture_id, owner_project_uuid=owner_project_uuid
                )
                is None
            ):
                return None
            total_row = connection.execute(
                "SELECT COUNT(*) FROM parsed_posts WHERE run_id = ?", (run_id,)
            ).fetchone()
            rows = connection.execute(
                "SELECT * FROM parsed_posts WHERE run_id = ? ORDER BY ordinal "
                "LIMIT ? OFFSET ?",
                (run_id, limit, offset),
            ).fetchall()
            posts: list[PostParseObservationPage] = []
            for row in rows:
                ref_rows = connection.execute(
                    """SELECT * FROM parsed_post_references
                       WHERE run_id = ? AND post_ordinal = ? ORDER BY ordinal""",
                    (run_id, row["ordinal"]),
                ).fetchall()
                references = tuple(
                    PostReference(
                        cast(Literal["quote", "link"], str(ref["kind"])),
                        str(ref["reference_text"]),
                        _optional_string(ref["url"]),
                        _optional_string(ref["target_board_key"]),
                        _optional_string(ref["target_thread_key"]),
                        _optional_int(ref["target_number"]),
                    )
                    for ref in ref_rows
                )
                original_body = _optional_string(row["body"])
                body = (
                    None
                    if original_body is None
                    else original_body[body_offset : body_offset + body_chars]
                )
                next_body_offset = (
                    None
                    if original_body is None
                    or body_offset + body_chars >= len(original_body)
                    else body_offset + body_chars
                )
                observation = PostObservation(
                    int(row["ordinal"]),
                    _optional_int(row["original_number"]),
                    _optional_string(row["number_raw"]),
                    str(row["header_raw"]),
                    _optional_string(row["name_raw"]),
                    _optional_string(row["trip"]),
                    _optional_string(row["email"]),
                    _optional_string(row["datetime_raw"]),
                    _optional_string(row["datetime_iso"]),
                    _optional_string(row["uid"]),
                    body,
                    _optional_string(row["locator"]),
                    bool(row["deleted"]),
                    references,
                    bool(row["body_missing"]),
                    cast(PostBodyState, str(row["body_state"])),
                )
                posts.append(
                    PostParseObservationPage(observation, body_offset, next_body_offset)
                )
        total = 0 if total_row is None else int(total_row[0])
        next_offset = offset + len(posts) if offset + len(posts) < total else None
        return PostParseRunPage(record, total, offset, next_offset, tuple(posts))

    def count_runs(self) -> int:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT COUNT(*) FROM parse_runs").fetchone()
        return 0 if row is None else int(row[0])

    def count_posts(self, run_id: str | None = None) -> int:
        with closing(self._connect()) as connection:
            if run_id is None:
                row = connection.execute("SELECT COUNT(*) FROM parsed_posts").fetchone()
            else:
                row = connection.execute(
                    "SELECT COUNT(*) FROM parsed_posts WHERE run_id = ?", (run_id,)
                ).fetchone()
        return 0 if row is None else int(row[0])

    def _insert_post(
        self, connection: sqlite3.Connection, run_id: str, post: PostObservation
    ) -> None:
        connection.execute(
            """INSERT INTO parsed_posts (
                   run_id, ordinal, original_number, number_raw, header_raw, name_raw,
                   trip, email, datetime_raw, datetime_iso, uid, body, locator,
                   deleted, body_missing, body_state
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id,
                post.ordinal,
                post.original_number,
                post.number_raw,
                post.header_raw,
                post.name,
                post.trip,
                post.email,
                post.datetime_raw,
                post.datetime_iso,
                post.uid,
                post.body,
                post.locator,
                int(post.deleted),
                int(post.body_missing),
                _body_state(post),
            ),
        )
        for ordinal, reference in enumerate(post.references, start=1):
            connection.execute(
                """INSERT INTO parsed_post_references (
                       run_id, post_ordinal, ordinal, kind, reference_text, url,
                       target_board_key, target_thread_key, target_number
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    post.ordinal,
                    ordinal,
                    reference.kind,
                    reference.text,
                    reference.url,
                    reference.target_board_key,
                    reference.target_thread_key,
                    reference.target_number,
                ),
            )

    def _read_run(
        self,
        connection: sqlite3.Connection,
        record: PostParseRunRecord,
        reused: bool,
    ) -> PostParseRunResult:
        rows = connection.execute(
            "SELECT * FROM parsed_posts WHERE run_id = ? ORDER BY ordinal",
            (record.run_id,),
        ).fetchall()
        posts: list[PostObservation] = []
        for row in rows:
            ref_rows = connection.execute(
                """SELECT * FROM parsed_post_references
                   WHERE run_id = ? AND post_ordinal = ? ORDER BY ordinal""",
                (record.run_id, row["ordinal"]),
            ).fetchall()
            references = tuple(
                PostReference(
                    cast(Literal["quote", "link"], str(ref["kind"])),
                    str(ref["reference_text"]),
                    _optional_string(ref["url"]),
                    _optional_string(ref["target_board_key"]),
                    _optional_string(ref["target_thread_key"]),
                    _optional_int(ref["target_number"]),
                )
                for ref in ref_rows
            )
            posts.append(
                PostObservation(
                    int(row["ordinal"]),
                    _optional_int(row["original_number"]),
                    _optional_string(row["number_raw"]),
                    str(row["header_raw"]),
                    _optional_string(row["name_raw"]),
                    _optional_string(row["trip"]),
                    _optional_string(row["email"]),
                    _optional_string(row["datetime_raw"]),
                    _optional_string(row["datetime_iso"]),
                    _optional_string(row["uid"]),
                    _optional_string(row["body"]),
                    _optional_string(row["locator"]),
                    bool(row["deleted"]),
                    references,
                    bool(row["body_missing"]),
                    cast(PostBodyState, str(row["body_state"])),
                )
            )
        diagnostic_rows = connection.execute(
            "SELECT * FROM parse_diagnostics WHERE run_id = ? ORDER BY ordinal",
            (record.run_id,),
        ).fetchall()
        diagnostics = tuple(
            Diagnostic(
                str(row["code"]),
                cast(DiagnosticSeverity, str(row["severity"])),
                str(row["message"]),
                _optional_string(row["reference"]),
            )
            for row in diagnostic_rows
        )
        link_rows = connection.execute(
            """SELECT * FROM parse_source_links WHERE run_id = ?
               ORDER BY owner_kind, owner_ordinal, ordinal""",
            (record.run_id,),
        ).fetchall()
        source_links = tuple(
            SourceLinkCandidate(
                str(row["owner_kind"]),
                int(row["owner_ordinal"]),
                int(row["ordinal"]),
                str(row["url"]),
                str(row["purpose"]),
                str(row["display_text"]),
                _optional_int(row["target_number"]),
            )
            for row in link_rows
        )
        metadata = json.loads(
            str(
                connection.execute(
                    "SELECT page_metadata_json FROM parse_runs WHERE run_id = ?",
                    (record.run_id,),
                ).fetchone()[0]
            )
        )
        page = ParsePage(
            record.page_kind,
            record.parser_status,
            record.title,
            _thread_identity(metadata.get("thread_identity")),
            tuple(posts),
            article=_article_observation(metadata.get("article")),
            source_links=source_links,
            diagnostics=diagnostics,
        )
        return PostParseRunResult(record, page, reused)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode=rw", uri=True, timeout=5.0
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _connect_readonly(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode=ro", uri=True, timeout=5.0
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection


def _validate_page(limit: int, offset: int) -> None:
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if (
        not isinstance(offset, int)
        or isinstance(offset, bool)
        or not 0 <= offset <= 1_000_000
    ):
        raise ValueError("offset must be between 0 and 1000000")
