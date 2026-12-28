"""Schema and row conversion helpers for the internal post parse store."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime
from typing import cast

from novel_core._internal_archive_post_parse_models import (
    ParseResultStatus,
    PostParseRunRecord,
    PostParseStoreSchemaError,
)
from novel_core.internal_archive_parsing.models import (
    ArticleObservation,
    PageKind,
    ParsePage,
    ParseStatus,
    PostBodyState,
    PostObservation,
    ThreadIdentity,
)

_DATABASE_NAME = "post-parse.sqlite3"
_SCHEMA_VERSION = 1


def _create_schema(connection: sqlite3.Connection, workspace_id: str) -> None:
    connection.execute(
        """CREATE TABLE parse_workspace_metadata (
               singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
               workspace_id TEXT NOT NULL,
               created_at TEXT NOT NULL
           )"""
    )
    connection.execute(
        "INSERT INTO parse_workspace_metadata VALUES (1, ?, ?)",
        (workspace_id, datetime.now(UTC).isoformat(timespec="seconds")),
    )
    connection.execute(
        """CREATE TABLE parse_runs (
               run_id TEXT PRIMARY KEY CHECK (length(run_id) = 64),
               workspace_id TEXT NOT NULL,
               capture_id INTEGER NOT NULL CHECK (capture_id > 0),
               raw_sha256 TEXT NOT NULL CHECK (length(raw_sha256) = 64),
               seed_kind TEXT NOT NULL,
               source_url TEXT NOT NULL,
               requested_url TEXT,
               final_url TEXT,
               parser_id TEXT NOT NULL,
               parser_version TEXT NOT NULL,
               settings_json TEXT NOT NULL,
               page_kind TEXT NOT NULL CHECK (
                   page_kind IN ('thread', 'aggregator_article')
               ),
               title TEXT,
               encoding TEXT NOT NULL,
               encoding_source TEXT NOT NULL,
               parser_status TEXT NOT NULL CHECK (
                   parser_status IN ('succeeded', 'partial')
               ),
               status TEXT NOT NULL CHECK (
                   status IN ('succeeded', 'partial', 'empty')
               ),
               record_count INTEGER NOT NULL CHECK (record_count >= 0),
               page_metadata_json TEXT NOT NULL,
               created_at TEXT NOT NULL
           )"""
    )
    connection.execute(
        """CREATE TABLE parsed_posts (
               run_id TEXT NOT NULL REFERENCES parse_runs(run_id) ON DELETE CASCADE,
               ordinal INTEGER NOT NULL CHECK (ordinal > 0),
               original_number INTEGER,
               number_raw TEXT,
               header_raw TEXT NOT NULL,
               name_raw TEXT,
               trip TEXT,
               email TEXT,
               datetime_raw TEXT,
               datetime_iso TEXT,
               uid TEXT,
               body TEXT,
               locator TEXT,
               deleted INTEGER NOT NULL CHECK (deleted IN (0, 1)),
               body_missing INTEGER NOT NULL CHECK (body_missing IN (0, 1)),
               body_state TEXT NOT NULL CHECK (
                   body_state IN (
                       'present', 'empty', 'missing', 'deleted', 'unknown'
                   )
               ),
               PRIMARY KEY (run_id, ordinal)
           )"""
    )
    connection.execute(
        """CREATE TABLE parsed_post_references (
               run_id TEXT NOT NULL,
               post_ordinal INTEGER NOT NULL,
               ordinal INTEGER NOT NULL CHECK (ordinal > 0),
               kind TEXT NOT NULL CHECK (kind IN ('quote', 'link')),
               reference_text TEXT NOT NULL,
               url TEXT,
               target_board_key TEXT,
               target_thread_key TEXT,
               target_number INTEGER,
               PRIMARY KEY (run_id, post_ordinal, ordinal),
               FOREIGN KEY (run_id, post_ordinal)
                   REFERENCES parsed_posts(run_id, ordinal) ON DELETE CASCADE
           )"""
    )
    connection.execute(
        """CREATE TABLE parse_diagnostics (
               run_id TEXT NOT NULL REFERENCES parse_runs(run_id) ON DELETE CASCADE,
               ordinal INTEGER NOT NULL CHECK (ordinal > 0),
               code TEXT NOT NULL,
               severity TEXT NOT NULL CHECK (
                   severity IN ('info', 'warning', 'error')
               ),
               reference TEXT,
               message TEXT NOT NULL,
               PRIMARY KEY (run_id, ordinal)
           )"""
    )
    connection.execute(
        """CREATE TABLE parse_source_links (
               run_id TEXT NOT NULL REFERENCES parse_runs(run_id) ON DELETE CASCADE,
               owner_kind TEXT NOT NULL,
               owner_ordinal INTEGER NOT NULL CHECK (owner_ordinal > 0),
               ordinal INTEGER NOT NULL CHECK (ordinal > 0),
               url TEXT NOT NULL,
               purpose TEXT NOT NULL,
               display_text TEXT NOT NULL,
               target_number INTEGER,
               PRIMARY KEY (run_id, owner_kind, owner_ordinal, ordinal)
           )"""
    )
    connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")


def _validate_schema(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None or int(version[0]) != _SCHEMA_VERSION:
        raise PostParseStoreSchemaError("internal Archive parse schema is unsupported")
    expected = {
        "parse_workspace_metadata",
        "parse_runs",
        "parsed_posts",
        "parsed_post_references",
        "parse_diagnostics",
        "parse_source_links",
    }
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    if {str(row["name"]) for row in rows} != expected:
        raise PostParseStoreSchemaError("internal Archive parse tables are unsupported")
    expected_columns = {
        "parse_workspace_metadata": {"singleton", "workspace_id", "created_at"},
        "parse_runs": {
            "run_id",
            "workspace_id",
            "capture_id",
            "raw_sha256",
            "seed_kind",
            "source_url",
            "requested_url",
            "final_url",
            "parser_id",
            "parser_version",
            "settings_json",
            "page_kind",
            "title",
            "encoding",
            "encoding_source",
            "parser_status",
            "status",
            "record_count",
            "page_metadata_json",
            "created_at",
        },
        "parsed_posts": {
            "run_id",
            "ordinal",
            "original_number",
            "number_raw",
            "header_raw",
            "name_raw",
            "trip",
            "email",
            "datetime_raw",
            "datetime_iso",
            "uid",
            "body",
            "locator",
            "deleted",
            "body_missing",
            "body_state",
        },
        "parsed_post_references": {
            "run_id",
            "post_ordinal",
            "ordinal",
            "kind",
            "reference_text",
            "url",
            "target_board_key",
            "target_thread_key",
            "target_number",
        },
        "parse_diagnostics": {
            "run_id",
            "ordinal",
            "code",
            "severity",
            "reference",
            "message",
        },
        "parse_source_links": {
            "run_id",
            "owner_kind",
            "owner_ordinal",
            "ordinal",
            "url",
            "purpose",
            "display_text",
            "target_number",
        },
    }
    for table, columns in expected_columns.items():
        actual = {
            str(row["name"])
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if actual != columns:
            raise PostParseStoreSchemaError(
                f"internal Archive parse table {table} is unsupported"
            )


def _run_record(row: sqlite3.Row) -> PostParseRunRecord:
    return PostParseRunRecord(
        str(row["run_id"]),
        str(row["workspace_id"]),
        int(row["capture_id"]),
        str(row["raw_sha256"]),
        str(row["seed_kind"]),
        str(row["source_url"]),
        _optional_string(row["requested_url"]),
        _optional_string(row["final_url"]),
        str(row["parser_id"]),
        str(row["parser_version"]),
        str(row["settings_json"]),
        cast(PageKind, str(row["page_kind"])),
        _optional_string(row["title"]),
        str(row["encoding"]),
        str(row["encoding_source"]),
        cast(ParseStatus, str(row["parser_status"])),
        cast(ParseResultStatus, str(row["status"])),
        int(row["record_count"]),
        str(row["created_at"]),
    )


def _same_run_input(
    record: PostParseRunRecord,
    *,
    capture_id: int,
    raw_sha256: str,
    seed_kind: str,
    source_url: str,
    requested_url: str | None,
    final_url: str | None,
    parser_id: str,
    parser_version: str,
    settings_json: str,
    page_kind: PageKind,
    encoding: str,
    encoding_source: str,
) -> bool:
    return (
        record.capture_id,
        record.raw_sha256,
        record.seed_kind,
        record.source_url,
        record.requested_url,
        record.final_url,
        record.parser_id,
        record.parser_version,
        record.settings_json,
        record.page_kind,
        record.encoding,
        record.encoding_source,
    ) == (
        capture_id,
        raw_sha256,
        seed_kind,
        source_url,
        requested_url,
        final_url,
        parser_id,
        parser_version,
        settings_json,
        page_kind,
        encoding,
        encoding_source,
    )


def _page_metadata_json(page: ParsePage) -> str:
    return json.dumps(
        {
            "thread_identity": (
                None if page.thread_identity is None else asdict(page.thread_identity)
            ),
            "article": None if page.article is None else asdict(page.article),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _thread_identity(value: object) -> ThreadIdentity | None:
    if not isinstance(value, dict):
        return None
    return ThreadIdentity(
        str(value["provider"]),
        str(value["board_key"]),
        str(value["thread_key"]),
        str(value["canonical_url"]),
    )


def _article_observation(value: object) -> ArticleObservation | None:
    if not isinstance(value, dict):
        return None
    return ArticleObservation(
        str(value["site_key"]),
        str(value["article_key"]),
        str(value["canonical_url"]),
        _optional_string(value.get("title")),
        _optional_string(value.get("published_at_raw")),
        _optional_string(value.get("original_thread_url")),
    )


def _body_state(post: PostObservation) -> PostBodyState:
    if post.body_state not in (None, "unknown"):
        return post.body_state
    if post.deleted:
        return "deleted"
    if post.body_missing or post.body is None:
        return "missing"
    return "empty" if post.body == "" else "present"


def _optional_string(value: object) -> str | None:
    return None if value is None else str(value)


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, str)):
        return int(value)
    raise ValueError("stored integer has an invalid type")
