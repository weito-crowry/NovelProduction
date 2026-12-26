"""Strict read-only access to explicitly allowed AAArchive workspaces."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID

from novel_api.integrated_project_registry_service import (
    ArchiveProjectMissingError,
    ArchiveProjectResolution,
    ArchiveReadOnlyGateway,
    ArchiveReferenceError,
    ArchiveRootNotAllowedError,
    ArchiveWorkspaceMissingError,
)

_ARCHIVE_SCHEMA_VERSION = 7
_PROJECTS_COLUMNS = {
    "id": ("TEXT", 0, 1),
    "name": ("TEXT", 1, 0),
    "created_at": ("TEXT", 1, 0),
}


class ArchiveGatewayConfigurationError(ArchiveReferenceError):
    """Raised when explicit allowed-root configuration is missing or invalid."""


class ArchiveProjectIdentityError(ArchiveReferenceError):
    """Raised when an Archive project UUID is not in canonical UUID form."""


class ArchiveSchemaError(ArchiveReferenceError):
    """Raised when an Archive workspace is not using the supported schema v7."""


class ArchiveDatabaseError(ArchiveReferenceError):
    """Raised when an existing Archive database cannot be read as SQLite."""


class ArchiveReadOnlySQLiteGateway:
    """Resolve v7 project IDs without creating or modifying Archive data."""

    def __init__(self, allowed_roots: tuple[Path, ...] = ()) -> None:
        if not isinstance(allowed_roots, tuple) or not allowed_roots:
            raise ArchiveGatewayConfigurationError(
                "an explicit non-empty tuple of Archive workspace roots is required"
            )
        roots: list[Path] = []
        for root in allowed_roots:
            if not isinstance(root, Path):
                raise ArchiveGatewayConfigurationError(
                    "Archive workspace roots must be Path values"
                )
            try:
                resolved = root.expanduser().resolve(strict=True)
            except (OSError, RuntimeError) as error:
                raise ArchiveGatewayConfigurationError(
                    "an Archive workspace root does not exist"
                ) from error
            if not resolved.is_dir():
                raise ArchiveGatewayConfigurationError(
                    "Archive workspace roots must be existing directories"
                )
            roots.append(resolved)
        self._allowed_roots = tuple(roots)

    def resolve_project(
        self, root_path: Path, archive_project_uuid: str
    ) -> ArchiveProjectResolution:
        project_uuid = self._validate_project_uuid(archive_project_uuid)
        try:
            workspace = root_path.expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise ArchiveWorkspaceMissingError(
                "Archive workspace directory was not found"
            ) from error
        if not workspace.is_dir():
            raise ArchiveWorkspaceMissingError(
                "Archive workspace directory was not found"
            )
        if not self._is_allowed(workspace):
            raise ArchiveRootNotAllowedError(
                "Archive workspace is outside configured allowed roots"
            )

        db_path = workspace / "archive.sqlite3"
        try:
            resolved_db_path = db_path.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise ArchiveWorkspaceMissingError(
                "Archive workspace database was not found"
            ) from error
        if not resolved_db_path.is_file():
            raise ArchiveWorkspaceMissingError(
                "Archive workspace database was not found"
            )
        if not self._is_allowed(resolved_db_path):
            raise ArchiveRootNotAllowedError(
                "Archive workspace database is outside configured allowed roots"
            )

        try:
            uri = f"{resolved_db_path.as_uri()}?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as connection:
                connection.row_factory = sqlite3.Row
                self._validate_schema(connection)
                row = connection.execute(
                    "SELECT id FROM projects WHERE id = ?", (project_uuid,)
                ).fetchone()
                if row is None or row["id"] != project_uuid:
                    raise ArchiveProjectMissingError(
                        "Archive project UUID was not found in this workspace"
                    )
        except ArchiveReferenceError:
            raise
        except sqlite3.DatabaseError as error:
            raise ArchiveDatabaseError(
                "Archive workspace database could not be read"
            ) from error

        return ArchiveProjectResolution(workspace, project_uuid)

    def _is_allowed(self, selected: Path) -> bool:
        return any(
            selected == root or selected.is_relative_to(root)
            for root in self._allowed_roots
        )

    @staticmethod
    def _validate_project_uuid(value: str) -> str:
        if not isinstance(value, str):
            raise ArchiveProjectIdentityError("Archive project UUID is invalid")
        try:
            canonical = str(UUID(value))
        except ValueError as error:
            raise ArchiveProjectIdentityError(
                "Archive project UUID is invalid"
            ) from error
        if canonical != value:
            raise ArchiveProjectIdentityError("Archive project UUID is invalid")
        return canonical

    @staticmethod
    def _validate_schema(connection: sqlite3.Connection) -> None:
        version_row = connection.execute("PRAGMA user_version").fetchone()
        if version_row is None or version_row[0] != _ARCHIVE_SCHEMA_VERSION:
            raise ArchiveSchemaError("Archive workspace schema version is unsupported")
        table = connection.execute(
            "SELECT type FROM sqlite_master WHERE name = 'projects'"
        ).fetchone()
        if table is None or table["type"] != "table":
            raise ArchiveSchemaError("Archive workspace projects table is missing")
        columns = connection.execute("PRAGMA table_info(projects)").fetchall()
        actual = {
            str(column["name"]): (
                str(column["type"]).upper(),
                int(column["notnull"]),
                int(column["pk"]),
            )
            for column in columns
        }
        if actual != _PROJECTS_COLUMNS:
            raise ArchiveSchemaError("Archive workspace projects schema is unsupported")


def create_archive_read_only_gateway(
    allowed_roots: tuple[Path, ...],
) -> ArchiveReadOnlyGateway:
    """Build a gateway only from caller-supplied allowed roots."""
    return ArchiveReadOnlySQLiteGateway(allowed_roots)
