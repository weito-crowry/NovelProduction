from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from novel_core.phase6_backup.models import BackupError, canonical_json_bytes

_PROJECT_ID_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$", re.ASCII)
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$", re.ASCII)


def inspect_database(path: Path) -> dict[str, Any]:
    connection = _open_readonly(path)
    try:
        schema_rows = connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
        schema_material = [
            [str(row[0]), str(row[1]), str(row[2]), row[3]] for row in schema_rows
        ]
        tables = [
            str(row[1])
            for row in schema_rows
            if row[0] == "table" and not str(row[1]).startswith("sqlite_")
        ]
        row_counts = {table: _count_rows(connection, table) for table in sorted(tables)}
        migration_ledger = _migration_ledger(connection)
        integrity = _integrity_check(connection)
        foreign_keys = _foreign_key_check(connection)
        project_uuids = _project_uuids(connection)
        draft_lineage = _draft_lineage(connection)
        raw_artifacts = _raw_artifact_rows(connection)
        version = connection.execute("PRAGMA user_version").fetchone()
        return {
            "user_version": int(version[0]) if version else 0,
            "schema_sha256": hashlib.sha256(
                canonical_json_bytes(schema_material)
            ).hexdigest(),
            "table_row_counts": row_counts,
            "schema_migrations": migration_ledger,
            "migration_005": _migration_005_state(migration_ledger),
            "integrity_check": integrity,
            "foreign_key_check": foreign_keys,
            "archive_project_uuids": project_uuids,
            "draft_lineage": draft_lineage,
            "raw_artifacts": raw_artifacts,
            "registry_data": _registry_data(connection),
        }
    except sqlite3.DatabaseError as exc:
        raise BackupError("sqlite_inspection_failed") from exc
    finally:
        connection.close()


def inspect_project_metadata(path: Path, *, directory_slug: str) -> dict[str, Any]:
    if _PROJECT_ID_PATTERN.fullmatch(directory_slug) is None:
        return {"novel_slug": None, "metadata_status": "non_project_directory"}
    metadata_path = path / "project.json"
    if not metadata_path.exists():
        return {"novel_slug": directory_slug, "metadata_status": "missing"}
    try:
        value = json.loads(metadata_path.read_text(encoding="utf-8"))
    except OSError, UnicodeError, json.JSONDecodeError:
        return {"novel_slug": directory_slug, "metadata_status": "invalid"}
    if not isinstance(value, dict):
        return {"novel_slug": directory_slug, "metadata_status": "invalid"}
    project_id = value.get("project_id")
    if project_id is not None and project_id != directory_slug:
        return {"novel_slug": directory_slug, "metadata_status": "project_id_mismatch"}
    return {
        "novel_slug": directory_slug,
        "metadata_status": "ok" if project_id == directory_slug else "id_missing",
        "project_status": value.get("status")
        if value.get("status") in {"active", "archived"}
        else None,
    }


def inspect_registry_resolution(
    registry_data: dict[str, Any],
    *,
    archives: list[dict[str, Any]],
    novel_slugs: set[str],
) -> dict[str, Any]:
    if registry_data.get("status") != "ok":
        return {
            "status": "invalid_schema",
            "archive_links": _empty_check(),
            "novel_links": _empty_check(),
        }
    workspaces = {
        str(item["workspace_id"]): _normalized_path(str(item["root_path"]))
        for item in registry_data.get("workspaces", [])
    }
    archive_total = 0
    archive_resolved = 0
    for item in registry_data.get("archive_links", []):
        archive_total += 1
        expected_root = workspaces.get(str(item["workspace_id"]))
        if expected_root is None:
            continue
        if any(
            archive.get("workspace_path") == expected_root
            and str(item["archive_project_uuid"]) in archive.get("project_uuids", [])
            for archive in archives
        ):
            archive_resolved += 1
    novel_total = 0
    novel_resolved = 0
    for item in registry_data.get("novel_links", []):
        novel_total += 1
        if str(item["novel_slug"]) in novel_slugs:
            novel_resolved += 1
    return {
        "status": "ok"
        if archive_total == archive_resolved and novel_total == novel_resolved
        else "unresolved_links",
        "archive_links": {
            "count": archive_total,
            "resolved_count": archive_resolved,
            "unresolved_count": archive_total - archive_resolved,
        },
        "novel_links": {
            "count": novel_total,
            "resolved_count": novel_resolved,
            "unresolved_count": novel_total - novel_resolved,
        },
    }


def _open_readonly(path: Path) -> sqlite3.Connection:
    try:
        connection = sqlite3.connect(
            f"{path.resolve(strict=True).as_uri()}?mode=ro", uri=True, timeout=5.0
        )
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection
    except (OSError, sqlite3.DatabaseError) as exc:
        raise BackupError("sqlite_readonly_open_failed") from exc


def _table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    escaped = table.replace('"', '""')
    return {
        str(row[1]).lower()
        for row in connection.execute(f'PRAGMA table_info("{escaped}")')
    }


def _count_rows(connection: sqlite3.Connection, table: str) -> int:
    escaped = table.replace('"', '""')
    row = connection.execute(f'SELECT COUNT(*) FROM "{escaped}"').fetchone()
    return int(row[0]) if row else 0


def _migration_ledger(connection: sqlite3.Connection) -> dict[str, Any]:
    if "schema_migrations" not in _table_names(connection):
        return {"status": "absent", "entries": []}
    columns = _table_columns(connection, "schema_migrations")
    if not {"version", "checksum"}.issubset(columns):
        return {"status": "unsupported_schema", "entries": []}
    entries = [
        {"version": str(row[0]), "checksum": str(row[1])}
        for row in connection.execute(
            'SELECT version, checksum FROM "schema_migrations" ORDER BY version'
        )
    ]
    return {"status": "ok", "entries": entries}


def _migration_005_state(ledger: dict[str, Any]) -> dict[str, Any]:
    if ledger["status"] != "ok":
        return {"status": "unavailable", "checksum": None}
    for entry in ledger["entries"]:
        if entry["version"] in {"005", "005_structured_drafts.sql"}:
            return {"status": "applied", "checksum": entry["checksum"]}
    return {"status": "not_applied", "checksum": None}


def _integrity_check(connection: sqlite3.Connection) -> dict[str, Any]:
    result_count = 0
    error_count = 0
    for (message,) in connection.execute("PRAGMA integrity_check"):
        result_count += 1
        if str(message).lower() != "ok":
            error_count += 1
    return {
        "status": "ok" if result_count == 1 and error_count == 0 else "failed",
        "result_count": result_count,
        "error_count": error_count,
    }


def _foreign_key_check(connection: sqlite3.Connection) -> dict[str, Any]:
    violation_count = sum(1 for _ in connection.execute("PRAGMA foreign_key_check"))
    return {
        "status": "ok" if violation_count == 0 else "failed",
        "violation_count": violation_count,
    }


def _project_uuids(connection: sqlite3.Connection) -> list[str]:
    if "projects" not in _table_names(connection):
        return []
    columns = _table_columns(connection, "projects")
    if "id" not in columns:
        return []
    return sorted(
        str(row[0]) for row in connection.execute('SELECT "id" FROM "projects"')
    )


def _draft_lineage(connection: sqlite3.Connection) -> dict[str, Any]:
    if "drafts" not in _table_names(connection):
        return {"status": "not_applicable", "row_count": 0, "issue_count": 0}
    columns = _table_columns(connection, "drafts")
    required = {"id", "work_id", "episode_id", "revision", "parent_draft_id"}
    if not required.issubset(columns):
        return {"status": "unsupported_schema", "row_count": 0, "issue_count": 1}

    row_count = 0
    issue_count = 0
    last_group: tuple[str, str] | None = None
    previous_revision = 0
    previous_id: str | None = None
    cursor = connection.execute(
        "SELECT id, work_id, episode_id, revision, parent_draft_id FROM drafts "
        "ORDER BY work_id, episode_id, revision, id"
    )
    for row in cursor:
        row_count += 1
        group = (str(row[1]), str(row[2]))
        revision = int(row[3])
        draft_id = str(row[0])
        parent_id = None if row[4] is None else str(row[4])
        if group != last_group:
            expected_revision = 1
            expected_parent = None
            last_group = group
        else:
            expected_revision = previous_revision + 1
            expected_parent = previous_id
        if revision != expected_revision or parent_id != expected_parent:
            issue_count += 1
        previous_revision = revision
        previous_id = draft_id
    return {
        "status": "ok" if issue_count == 0 else "failed",
        "row_count": row_count,
        "issue_count": issue_count,
    }


def _raw_artifact_rows(connection: sqlite3.Connection) -> dict[str, Any]:
    if "raw_artifacts" not in _table_names(connection):
        return {"status": "not_applicable", "references": []}
    columns = _table_columns(connection, "raw_artifacts")
    digest_column = "sha256" if "sha256" in columns else "artifact_sha256"
    size_column = next(
        (name for name in ("size_bytes", "byte_size", "size") if name in columns),
        None,
    )
    path_column = next(
        (name for name in ("relative_path", "path", "storage_path") if name in columns),
        None,
    )
    if digest_column not in columns or size_column is None:
        return {"status": "unsupported_schema", "references": []}
    selected_columns = [digest_column, size_column]
    if path_column is not None:
        selected_columns.append(path_column)
    query_columns = ", ".join(f'"{column}"' for column in selected_columns)
    references: list[dict[str, Any]] = []
    for row in connection.execute(f'SELECT {query_columns} FROM "raw_artifacts"'):
        digest = str(row[0]).lower()
        if _SHA256_PATTERN.fullmatch(digest) is None:
            references.append({"status": "invalid_digest"})
            continue
        record: dict[str, Any] = {"sha256": digest, "size_bytes": int(row[1])}
        if path_column is not None and row[2] is not None:
            record["relative_path"] = str(row[2])
        references.append(record)
    return {"status": "ok", "references": references}


def _empty_check() -> dict[str, int]:
    return {"count": 0, "resolved_count": 0, "unresolved_count": 0}


def _registry_data(connection: sqlite3.Connection) -> dict[str, Any]:
    required = {
        "integrated_projects",
        "archive_workspaces",
        "archive_project_links",
        "novel_project_links",
    }
    if not required.issubset(_table_names(connection)):
        return {"status": "not_applicable"}
    return {
        "status": "ok",
        "workspaces": [
            {"workspace_id": str(row[0]), "root_path": str(row[1])}
            for row in connection.execute(
                "SELECT workspace_id, root_path FROM archive_workspaces"
            )
        ],
        "archive_links": [
            {"archive_project_uuid": str(row[0]), "workspace_id": str(row[1])}
            for row in connection.execute(
                "SELECT archive_project_uuid, workspace_id FROM archive_project_links"
            )
        ],
        "novel_links": [
            {"novel_slug": str(row[0])}
            for row in connection.execute("SELECT novel_slug FROM novel_project_links")
        ],
    }


def _normalized_path(value: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(value)))
