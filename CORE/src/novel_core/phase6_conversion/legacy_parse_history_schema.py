"""Schema contract for the isolated legacy parse history store."""

from __future__ import annotations

import sqlite3

LEGACY_PARSE_HISTORY_DATABASE = "legacy-parse-history.sqlite3"
LEGACY_PARSE_HISTORY_WIP_DATABASE = "legacy-parse-history.sqlite3.wip"
LEGACY_PARSE_HISTORY_STATE_FILE = "legacy-parse-history-import.json"
LEGACY_PARSE_HISTORY_SCHEMA_VERSION = 1

LEGACY_PARSE_ROOT_TABLES = (
    "parse_records",
    "posts",
    "post_observations",
    "post_references",
    "parse_diagnostics",
    "listed_posts",
    "article_observations",
    "source_link_candidates",
)
LEGACY_PARSE_ASSOCIATED_TABLES = ("thread_observations",)

# Parent tables precede their children. The tuple is also the stable import order.
LEGACY_PARSE_TABLE_ORDER = (
    "projects",
    "raw_artifacts",
    "boards",
    "aggregate_articles",
    "fetch_records",
    "threads",
    "parse_records",
    "posts",
    "thread_observations",
    "post_observations",
    "listed_posts",
    "article_observations",
    "source_link_candidates",
    "parse_diagnostics",
    "post_references",
)

LEGACY_PARSE_COLUMNS = {
    "projects": (
        "id",
        "name",
        "created_at",
    ),
    "raw_artifacts": (
        "sha256",
        "size_bytes",
        "relative_path",
        "created_at",
    ),
    "boards": (
        "id",
        "provider",
        "board_key",
        "canonical_url",
    ),
    "aggregate_articles": (
        "id",
        "site_key",
        "article_key",
        "canonical_url",
    ),
    "fetch_records": (
        "id",
        "project_id",
        "source_kind",
        "requested_url",
        "final_url",
        "import_name",
        "started_at",
        "finished_at",
        "http_status",
        "content_type",
        "charset_hint",
        "artifact_sha256",
        "status",
        "error_kind",
        "error_message",
    ),
    "threads": (
        "id",
        "board_id",
        "thread_key",
        "title",
        "canonical_url",
    ),
    "parse_records": (
        "id",
        "fetch_id",
        "artifact_sha256",
        "requested_url",
        "final_url",
        "adapter_id",
        "adapter_revision",
        "page_kind",
        "title",
        "encoding",
        "encoding_source",
        "input_fingerprint",
        "status",
        "record_count",
        "created_at",
    ),
    "posts": (
        "id",
        "thread_id",
        "original_number",
    ),
    "thread_observations": (
        "id",
        "parse_id",
        "thread_id",
        "title",
        "observed_url",
        "thread_key_raw",
        "metadata_json",
    ),
    "post_observations": (
        "id",
        "parse_id",
        "post_id",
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
        "body_state",
    ),
    "listed_posts": (
        "id",
        "parse_id",
        "article_id",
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
        "body_state",
    ),
    "article_observations": (
        "id",
        "parse_id",
        "article_id",
        "title",
        "published_at_raw",
        "original_thread_url",
        "metadata_json",
    ),
    "source_link_candidates": (
        "id",
        "parse_id",
        "owner_kind",
        "owner_ordinal",
        "ordinal",
        "url",
        "purpose",
        "display_text",
        "target_board_key",
        "target_thread_key",
        "target_number",
    ),
    "parse_diagnostics": (
        "id",
        "parse_id",
        "ordinal",
        "code",
        "severity",
        "reference",
        "message",
    ),
    "post_references": (
        "id",
        "post_observation_id",
        "ordinal",
        "kind",
        "reference_text",
        "url",
        "target_board_key",
        "target_thread_key",
        "target_number",
    ),
}

LEGACY_PARSE_PRIMARY_KEYS = {
    table: ("sha256",) if table == "raw_artifacts" else ("id",)
    for table in LEGACY_PARSE_TABLE_ORDER
}

# (child column, parent table, parent column, ON DELETE action)
LEGACY_PARSE_FOREIGN_KEYS = {
    "projects": (),
    "raw_artifacts": (),
    "boards": (),
    "aggregate_articles": (),
    "fetch_records": (
        ("project_id", "projects", "id", "CASCADE"),
        ("artifact_sha256", "raw_artifacts", "sha256", "NO ACTION"),
    ),
    "threads": (("board_id", "boards", "id", "NO ACTION"),),
    "parse_records": (
        ("fetch_id", "fetch_records", "id", "NO ACTION"),
        ("artifact_sha256", "raw_artifacts", "sha256", "NO ACTION"),
    ),
    "posts": (("thread_id", "threads", "id", "NO ACTION"),),
    "thread_observations": (
        ("parse_id", "parse_records", "id", "CASCADE"),
        ("thread_id", "threads", "id", "NO ACTION"),
    ),
    "post_observations": (
        ("parse_id", "parse_records", "id", "CASCADE"),
        ("post_id", "posts", "id", "NO ACTION"),
    ),
    "listed_posts": (
        ("parse_id", "parse_records", "id", "CASCADE"),
        ("article_id", "aggregate_articles", "id", "NO ACTION"),
    ),
    "article_observations": (
        ("parse_id", "parse_records", "id", "CASCADE"),
        ("article_id", "aggregate_articles", "id", "NO ACTION"),
    ),
    "source_link_candidates": (("parse_id", "parse_records", "id", "CASCADE"),),
    "parse_diagnostics": (("parse_id", "parse_records", "id", "CASCADE"),),
    "post_references": (("post_observation_id", "post_observations", "id", "CASCADE"),),
}


def validate_legacy_parse_schema(
    connection: sqlite3.Connection, *, expected_user_version: int = 7
) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None or int(version[0]) != expected_user_version:
        raise ValueError("legacy_parse_schema_version_invalid")
    table_names = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"
        )
    }
    if not set(LEGACY_PARSE_TABLE_ORDER).issubset(table_names):
        raise ValueError("legacy_parse_dependency_missing")
    if expected_user_version == LEGACY_PARSE_HISTORY_SCHEMA_VERSION:
        expected_tables = set(LEGACY_PARSE_TABLE_ORDER) | {
            "legacy_parse_history_imports",
            "legacy_parse_history_tables",
            "legacy_parse_history_row_hashes",
        }
        if table_names != expected_tables:
            raise ValueError("legacy_parse_store_tables_invalid")
    for table in LEGACY_PARSE_TABLE_ORDER:
        info = connection.execute(f'PRAGMA table_info("{table}")').fetchall()
        columns = tuple(str(row[1]) for row in info)
        primary_key = tuple(
            str(row[1])
            for row in sorted(
                (row for row in info if int(row[5]) > 0), key=lambda row: int(row[5])
            )
        )
        if columns != LEGACY_PARSE_COLUMNS[table]:
            raise ValueError("legacy_parse_columns_invalid")
        if primary_key != LEGACY_PARSE_PRIMARY_KEYS[table]:
            raise ValueError("legacy_parse_primary_key_invalid")
        foreign_keys = {
            (str(row[3]), str(row[2]), str(row[4]), str(row[6]).upper())
            for row in connection.execute(f'PRAGMA foreign_key_list("{table}")')
        }
        if foreign_keys != set(LEGACY_PARSE_FOREIGN_KEYS[table]):
            raise ValueError("legacy_parse_foreign_keys_invalid")

    closure: set[str] = set()
    # thread_observations is the parse-scoped companion row retained with the
    # eight selected parse tables; its parent tables are included below too.
    pending = [*LEGACY_PARSE_ROOT_TABLES, *LEGACY_PARSE_ASSOCIATED_TABLES]
    while pending:
        table = pending.pop()
        if table in closure:
            continue
        closure.add(table)
        pending.extend(
            parent
            for _column, parent, _parent_column, _action in LEGACY_PARSE_FOREIGN_KEYS[
                table
            ]
            if parent not in closure
        )
    if closure != set(LEGACY_PARSE_TABLE_ORDER):
        raise ValueError("legacy_parse_dependency_closure_invalid")


def create_history_metadata_schema(connection: sqlite3.Connection) -> None:
    statements = (
        """CREATE TABLE legacy_parse_history_imports (
               singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
               schema_version INTEGER NOT NULL CHECK (schema_version = 1),
               workspace_id TEXT NOT NULL,
               archive_project_uuid TEXT NOT NULL,
               backup_set_id TEXT NOT NULL,
               source_database_sha256 TEXT NOT NULL,
               operation_sha256 TEXT NOT NULL,
               status TEXT NOT NULL CHECK (status IN ('in_progress', 'complete')),
               table_count INTEGER NOT NULL CHECK (table_count >= 0),
               row_count INTEGER NOT NULL CHECK (row_count >= 0),
               created_at TEXT NOT NULL,
               completed_at TEXT
           )""",
        """CREATE TABLE legacy_parse_history_tables (
               source_table TEXT PRIMARY KEY,
               target_store TEXT NOT NULL,
               source_sha256 TEXT NOT NULL,
               source_row_count INTEGER NOT NULL CHECK (source_row_count >= 0)
           )""",
        """CREATE TABLE legacy_parse_history_row_hashes (
               workspace_id TEXT NOT NULL,
               archive_project_uuid TEXT NOT NULL,
               backup_set_id TEXT NOT NULL,
               source_table TEXT NOT NULL
                   REFERENCES legacy_parse_history_tables(source_table),
               legacy_pk_json TEXT NOT NULL,
               source_row_sha256 TEXT NOT NULL,
               PRIMARY KEY (
                   workspace_id, archive_project_uuid, source_table, legacy_pk_json
               )
           )""",
    )
    for statement in statements:
        connection.execute(statement)
    connection.execute(f"PRAGMA user_version = {LEGACY_PARSE_HISTORY_SCHEMA_VERSION}")


def install_legacy_history_immutability(connection: sqlite3.Connection) -> None:
    for table in (
        *LEGACY_PARSE_TABLE_ORDER,
        "legacy_parse_history_imports",
        "legacy_parse_history_tables",
        "legacy_parse_history_row_hashes",
    ):
        for action in ("UPDATE", "DELETE"):
            trigger = f"legacy_parse_immutable_{table}_{action.lower()}"
            connection.execute(
                f"""CREATE TRIGGER {trigger}
                    BEFORE {action} ON "{table}"
                    BEGIN
                        SELECT RAISE(ABORT, 'legacy parse history is immutable');
                    END"""
            )


def copy_legacy_table_schema(
    source: sqlite3.Connection,
    target: sqlite3.Connection,
    *,
    table_order: tuple[str, ...] = LEGACY_PARSE_TABLE_ORDER,
) -> None:
    for table in table_order:
        row = source.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name = ?", (table,)
        ).fetchone()
        if row is None or not isinstance(row[0], str):
            raise ValueError("legacy_parse_table_ddl_missing")
        target.execute(str(row[0]))
    for table in table_order:
        rows = source.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name = ? "
            "AND sql IS NOT NULL ORDER BY name",
            (table,),
        ).fetchall()
        for row in rows:
            if not isinstance(row[0], str):
                raise ValueError("legacy_parse_index_ddl_invalid")
            target.execute(str(row[0]))


def validate_legacy_table_definitions(
    source: sqlite3.Connection,
    target: sqlite3.Connection,
    *,
    table_order: tuple[str, ...] = LEGACY_PARSE_TABLE_ORDER,
) -> None:
    for table in table_order:
        source_table = source.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        target_table = target.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if (
            source_table is None
            or target_table is None
            or source_table[0] != target_table[0]
        ):
            raise ValueError("legacy_parse_table_definition_mismatch")
        source_indexes = tuple(
            (str(row[0]), str(row[1]))
            for row in source.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type='index' AND tbl_name=? AND sql IS NOT NULL ORDER BY name",
                (table,),
            )
        )
        target_indexes = tuple(
            (str(row[0]), str(row[1]))
            for row in target.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type='index' AND tbl_name=? AND sql IS NOT NULL ORDER BY name",
                (table,),
            )
        )
        if source_indexes != target_indexes:
            raise ValueError("legacy_parse_index_definition_mismatch")
