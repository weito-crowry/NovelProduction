"""Read-only B1 stage validation and exact legacy row identity helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import UUID

from novel_core.phase6_backup.models import (
    BackupError,
    ensure_no_links,
    ensure_safe_child,
    load_json,
    sha256_file,
)
from novel_core.phase6_backup.stage_validation import (
    validate_restore_report,
    validate_stage_contents,
)
from novel_core.phase6_conversion.models import ArchiveSelection, ConversionError

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def verify_backup_stage(stage: Path) -> dict[str, Any]:
    """Require a complete, current B1 restore stage before reading legacy rows."""
    try:
        raw_stage = Path(stage).expanduser()
        ensure_no_links(raw_stage)
        resolved = raw_stage.resolve(strict=True)
        if not resolved.is_dir():
            raise ConversionError("source_stage_not_directory")
        manifest_path = ensure_safe_child(resolved, "backup-manifest.json")
        manifest = load_json(manifest_path)
        if (
            manifest.get("manifest_version") != 1
            or manifest.get("status") != "complete"
            or manifest.get("valid") is not True
            or not isinstance(manifest.get("backup_set_id"), str)
        ):
            raise ConversionError("source_stage_not_complete")
        checks = validate_stage_contents(resolved, manifest_path, manifest)
        validate_restore_report(resolved, manifest, checks)
        if any(item.get("status") != "ok" for item in checks.values()):
            raise ConversionError("source_stage_validation_failed")
        return {
            "stage": resolved,
            "manifest": manifest,
            "manifest_sha256": sha256_file(manifest_path)[1],
            "checks": checks,
        }
    except ConversionError:
        raise
    except (BackupError, OSError, RuntimeError, ValueError, TypeError) as error:
        raise ConversionError("source_stage_validation_failed") from error


def select_archives(
    verified: dict[str, Any],
    selections: dict[str, str],
    *,
    verify_database_hash: bool = True,
) -> tuple[ArchiveSelection, ...]:
    """Select explicit active archive assets and operator supplied workspace IDs.

    Callers that verify every selected row against a B2 row crosswalk can reuse
    the manifest digest without hashing the full archive database again.
    """
    if not selections:
        raise ConversionError("archive_selection_required")
    stage = verified["stage"]
    manifest = verified["manifest"]
    databases = manifest.get("databases")
    files = manifest.get("files")
    if not isinstance(databases, list) or not isinstance(files, list):
        raise ConversionError("source_manifest_inventory_invalid")
    database_by_id = {
        str(item.get("asset_id")): item for item in databases if isinstance(item, dict)
    }
    file_by_path = {
        str(item.get("backup_relative_path")): item
        for item in files
        if isinstance(item, dict)
    }
    result: list[ArchiveSelection] = []
    seen_projects: set[str] = set()
    seen_workspaces: set[str] = set()
    for asset_id, workspace_id in sorted(selections.items()):
        _validate_uuid(workspace_id, "workspace_id")
        if workspace_id in seen_workspaces:
            raise ConversionError("workspace_id_selected_twice")
        seen_workspaces.add(workspace_id)
        database = database_by_id.get(asset_id)
        if database is None:
            raise ConversionError("archive_database_not_in_stage")
        if database.get("source_root_role") != "archive":
            raise ConversionError("archive_database_not_active_eligible")
        database_path = ensure_safe_child(
            stage, str(database.get("backup_relative_path", ""))
        )
        if database_path.name != "archive.sqlite3" or not database_path.is_file():
            raise ConversionError("archive_database_file_invalid")
        database_record = file_by_path.get(database_path.relative_to(stage).as_posix())
        if (
            database_record is None
            or database_record.get("kind") != "legacy_archive_database"
            or database_record.get("source_root_role") != "archive"
        ):
            raise ConversionError("archive_database_manifest_link_invalid")
        digest = database_record.get("sha256")
        expected_size = int(database_record.get("size_bytes", -1))
        if verify_database_hash:
            size, actual_digest = sha256_file(database_path)
            if size != expected_size or actual_digest != digest:
                raise ConversionError("archive_database_hash_mismatch")
            digest = actual_digest
        elif (
            database_path.stat().st_size != expected_size
            or not isinstance(digest, str)
            or _SHA256.fullmatch(digest) is None
        ):
            raise ConversionError("archive_database_manifest_identity_invalid")
        inspection = database.get("inspection")
        if not isinstance(inspection, dict) or inspection.get("user_version") != 7:
            raise ConversionError("legacy_archive_schema_not_v7")
        table_counts = inspection.get("table_row_counts")
        if not isinstance(table_counts, dict):
            raise ConversionError("legacy_archive_table_inventory_missing")
        project_uuid = _project_uuid(database_path)
        canonical_project = str(UUID(project_uuid))
        if canonical_project in seen_projects:
            raise ConversionError("duplicate_active_archive_uuid")
        seen_projects.add(canonical_project)
        table_names = _table_names(database_path)
        if set(table_names) != set(table_counts):
            raise ConversionError("legacy_archive_table_inventory_changed")
        result.append(
            ArchiveSelection(
                asset_id=asset_id,
                workspace_id=workspace_id,
                project_uuid=project_uuid,
                workspace_key=str(database.get("workspace_key", "")),
                database_path=database_path,
                database_sha256=str(digest),
                table_names=table_names,
                expected_table_counts={
                    str(name): int(count) for name, count in table_counts.items()
                },
            )
        )
    return tuple(result)


def open_readonly(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def table_columns_and_primary_key(
    connection: sqlite3.Connection, table: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    info = connection.execute(
        f"PRAGMA table_info({quote_identifier(table)})"
    ).fetchall()
    columns = tuple(str(row[1]) for row in info)
    primary_key = tuple(
        str(row[1])
        for row in sorted(
            (row for row in info if int(row[5]) > 0), key=lambda row: int(row[5])
        )
    )
    if not columns:
        raise ConversionError("legacy_table_columns_missing")
    if not primary_key and "__phase6b2_source_rowid__" in columns:
        raise ConversionError("legacy_row_locator_column_conflict")
    return columns, primary_key


def table_rows(connection: sqlite3.Connection, table: str) -> Iterator[sqlite3.Row]:
    _, primary_key = table_columns_and_primary_key(connection, table)
    if not primary_key:
        yield from connection.execute(
            f"SELECT rowid AS __phase6b2_source_rowid__, * "
            f"FROM {quote_identifier(table)} ORDER BY rowid"
        )
        return
    ordering = ", ".join(quote_identifier(column) for column in primary_key)
    yield from connection.execute(
        f"SELECT * FROM {quote_identifier(table)} ORDER BY {ordering}"
    )


def row_crosswalk_material(
    row: sqlite3.Row, primary_key: tuple[str, ...]
) -> tuple[str, str]:
    """Return private canonical legacy PK JSON and a content-only row digest."""
    if primary_key:
        primary: object = {
            "legacy_pk": {name: _identity_value(row[name]) for name in primary_key}
        }
    else:
        primary = {
            "legacy_pk": None,
            "source_row_locator": {
                "sqlite_rowid": int(row["__phase6b2_source_rowid__"])
            },
        }
    record = [
        [str(name), _hash_value(row[name])]
        for name in row.keys()
        if name != "__phase6b2_source_rowid__"
    ]
    pk_json = json.dumps(
        primary, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    row_json = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    return pk_json, hashlib.sha256(row_json.encode("utf-8")).hexdigest()


def table_fingerprint(connection: sqlite3.Connection, table: str) -> tuple[str, int]:
    _, primary_key = table_columns_and_primary_key(connection, table)
    digest = hashlib.sha256()
    count = 0
    for row in table_rows(connection, table):
        legacy_pk, row_hash = row_crosswalk_material(row, primary_key)
        digest.update(legacy_pk.encode("utf-8"))
        digest.update(b"\0")
        digest.update(row_hash.encode("ascii"))
        digest.update(b"\n")
        count += 1
    return digest.hexdigest(), count


def project_uuid_from_database(path: Path) -> str:
    return _project_uuid(path)


def _project_uuid(path: Path) -> str:
    try:
        with closing(open_readonly(path)) as connection:
            rows = connection.execute('SELECT id FROM "projects"').fetchall()
            if len(rows) != 1 or not isinstance(rows[0][0], str):
                raise ConversionError("legacy_project_identity_not_unique")
            value = str(rows[0][0])
            UUID(value)
            return value
    except ConversionError:
        raise
    except (sqlite3.DatabaseError, ValueError, TypeError) as error:
        raise ConversionError("legacy_project_identity_invalid") from error


def _table_names(path: Path) -> tuple[str, ...]:
    try:
        with closing(open_readonly(path)) as connection:
            rows = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            return tuple(str(row[0]) for row in rows)
    except sqlite3.DatabaseError as error:
        raise ConversionError("legacy_archive_schema_read_failed") from error


def _validate_uuid(value: str, label: str) -> str:
    try:
        canonical = str(UUID(value))
    except (ValueError, TypeError, AttributeError) as error:
        raise ConversionError(f"{label}_invalid") from error
    if canonical != value:
        raise ConversionError(f"{label}_must_be_canonical")
    return canonical


def _identity_value(value: object) -> object:
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "integer", "value": int(value)}
    if isinstance(value, int):
        return {"type": "integer", "value": value}
    if isinstance(value, float):
        return {"type": "float", "value": value.hex()}
    if isinstance(value, str):
        return {"type": "text", "value": value}
    if isinstance(value, bytes):
        return {
            "type": "blob",
            "base64": base64.b64encode(value).decode("ascii"),
        }
    raise ConversionError("legacy_value_type_unsupported")


def _hash_value(value: object) -> object:
    if isinstance(value, bytes):
        return {
            "type": "blob",
            "size": len(value),
            "sha256": hashlib.sha256(value).hexdigest(),
        }
    return _identity_value(value)
