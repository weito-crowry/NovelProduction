from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

SCHEMA_VERSION = 1
_BUSY_TIMEOUT_MS = 5_000
_NOVEL_SLUG_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$", re.ASCII)
_EXPECTED_COLUMNS: dict[str, tuple[str, ...]] = {
    "archive_project_links": (
        "integrated_project_id",
        "workspace_id",
        "archive_project_uuid",
    ),
    "archive_workspaces": ("workspace_id", "root_path"),
    "integrated_projects": (
        "integrated_project_id",
        "created_at",
        "updated_at",
    ),
    "novel_project_links": ("integrated_project_id", "novel_slug"),
}


class RegistryError(RuntimeError):
    """Base class for integrated-registry errors."""


class RegistryNotInitializedError(RegistryError):
    """Raised when a registry operation runs before explicit initialization."""


class UnsupportedRegistrySchemaVersionError(RegistryError):
    """Raised when the registry database has an unsupported schema version."""


class RegistrySchemaError(RegistryError):
    """Raised when a database does not match its declared registry schema."""


class RegistryNotFoundError(LookupError):
    """Raised when a registry identity does not exist."""


class ArchiveWorkspaceNotFoundError(RegistryNotFoundError):
    """Raised when an Archive reference names an unregistered workspace."""


class RegistryConflictError(RegistryError):
    """Raised when a link would claim an identity already used elsewhere."""


@dataclass(frozen=True, slots=True)
class ArchiveWorkspace:
    workspace_id: str
    root_path: str


@dataclass(frozen=True, slots=True)
class IntegratedProject:
    integrated_project_id: str
    created_at: str
    updated_at: str
    archive_workspace_id: str | None
    archive_project_uuid: str | None
    novel_slug: str | None


class IntegratedProjectRegistry:
    """Own the integration identity and its Archive/Novel references.

    Constructing this object is read-only. Call :meth:`initialize` explicitly
    before using the registry; this class never opens an Archive or story DB.
    """

    def __init__(self, data_root: Path) -> None:
        self._database_path = Path(data_root) / ".registry" / "registry.sqlite3"

    @property
    def database_path(self) -> Path:
        return self._database_path

    def initialize(self) -> None:
        """Create schema version 1 or verify an existing version 1 database."""
        self._database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._open_connection(allow_create=True)
        try:
            connection.execute("BEGIN IMMEDIATE")
            version = self._schema_version(connection)
            if version == SCHEMA_VERSION:
                self._validate_schema(connection)
                connection.commit()
                return
            if version != 0:
                raise UnsupportedRegistrySchemaVersionError(
                    f"unsupported registry schema version: {version}"
                )
            if self._user_objects(connection):
                raise RegistrySchemaError(
                    "unversioned registry database contains schema objects"
                )

            self._create_schema(connection)
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self._validate_schema(connection)
            connection.commit()
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    def register_workspace(self, root_path: str | os.PathLike[str]) -> ArchiveWorkspace:
        """Register a normalized absolute path, reusing its stable workspace ID."""
        normalized_path = _normalize_root_path(root_path)
        with self._write_connection() as connection:
            row = connection.execute(
                "SELECT workspace_id, root_path FROM archive_workspaces "
                "WHERE root_path = ?",
                (normalized_path,),
            ).fetchone()
            if row is not None:
                return ArchiveWorkspace(str(row["workspace_id"]), str(row["root_path"]))

            workspace = ArchiveWorkspace(str(uuid4()), normalized_path)
            connection.execute(
                "INSERT INTO archive_workspaces(workspace_id, root_path) VALUES (?, ?)",
                (workspace.workspace_id, workspace.root_path),
            )
            return workspace

    def move_workspace(
        self, workspace_id: str, root_path: str | os.PathLike[str]
    ) -> ArchiveWorkspace:
        """Move a workspace explicitly while retaining its identity."""
        selected_id = _validate_uuid(workspace_id, "workspace_id")
        normalized_path = _normalize_root_path(root_path)
        with self._write_connection() as connection:
            row = connection.execute(
                "SELECT root_path FROM archive_workspaces WHERE workspace_id = ?",
                (selected_id,),
            ).fetchone()
            if row is None:
                raise ArchiveWorkspaceNotFoundError("archive workspace not found")
            if str(row["root_path"]) == normalized_path:
                return ArchiveWorkspace(selected_id, normalized_path)

            collision = connection.execute(
                "SELECT workspace_id FROM archive_workspaces WHERE root_path = ?",
                (normalized_path,),
            ).fetchone()
            if collision is not None:
                raise RegistryConflictError("workspace root path is already registered")

            connection.execute(
                "UPDATE archive_workspaces SET root_path = ? WHERE workspace_id = ?",
                (normalized_path, selected_id),
            )
            return ArchiveWorkspace(selected_id, normalized_path)

    def register_project(
        self,
        *,
        archive_workspace_id: str | None = None,
        archive_project_uuid: str | None = None,
        novel_slug: str | None = None,
    ) -> IntegratedProject:
        """Create one identity with the requested reference or references.

        Repeating an already registered reference returns its integrated
        identity. Adding a missing side to an existing identity requires one
        of the explicit attach methods.
        """
        if (archive_workspace_id is None) != (archive_project_uuid is None):
            raise ValueError(
                "archive_workspace_id and archive_project_uuid must be paired"
            )
        if archive_workspace_id is None and novel_slug is None:
            raise ValueError("at least one Archive or Novel reference is required")

        selected_workspace_id = (
            None
            if archive_workspace_id is None
            else _validate_uuid(archive_workspace_id, "archive_workspace_id")
        )
        selected_archive_uuid = (
            None
            if archive_project_uuid is None
            else _validate_uuid(archive_project_uuid, "archive_project_uuid")
        )
        selected_novel_slug = (
            None if novel_slug is None else _validate_novel_slug(novel_slug)
        )

        with self._write_connection() as connection:
            archive_match: str | None = None
            novel_match: str | None = None
            if selected_workspace_id is not None and selected_archive_uuid is not None:
                row = connection.execute(
                    "SELECT integrated_project_id FROM archive_project_links "
                    "WHERE workspace_id = ? AND archive_project_uuid = ?",
                    (selected_workspace_id, selected_archive_uuid),
                ).fetchone()
                if row is not None:
                    archive_match = str(row["integrated_project_id"])
            if selected_novel_slug is not None:
                row = connection.execute(
                    "SELECT integrated_project_id FROM novel_project_links "
                    "WHERE novel_slug = ?",
                    (selected_novel_slug,),
                ).fetchone()
                if row is not None:
                    novel_match = str(row["integrated_project_id"])

            found_ids = {
                item for item in (archive_match, novel_match) if item is not None
            }
            if found_ids:
                if len(found_ids) == 1 and (
                    archive_match is None
                    or novel_match is None
                    or archive_match == novel_match
                ):
                    existing = self._get_project(connection, next(iter(found_ids)))
                    if selected_workspace_id is None and selected_novel_slug is None:
                        return existing
                    if selected_workspace_id is None or (
                        existing.archive_workspace_id == selected_workspace_id
                        and existing.archive_project_uuid == selected_archive_uuid
                    ):
                        if (
                            selected_novel_slug is None
                            or existing.novel_slug == selected_novel_slug
                        ):
                            return existing
                raise RegistryConflictError(
                    "a requested reference is already linked; "
                    "attach explicitly or use a new identity"
                )

            if selected_workspace_id is not None:
                workspace = connection.execute(
                    "SELECT 1 FROM archive_workspaces WHERE workspace_id = ?",
                    (selected_workspace_id,),
                ).fetchone()
                if workspace is None:
                    raise ArchiveWorkspaceNotFoundError("archive workspace not found")

            integrated_project_id = str(uuid4())
            timestamp = _utc_timestamp()
            connection.execute(
                "INSERT INTO integrated_projects "
                "(integrated_project_id, created_at, updated_at) VALUES (?, ?, ?)",
                (integrated_project_id, timestamp, timestamp),
            )
            if selected_workspace_id is not None and selected_archive_uuid is not None:
                connection.execute(
                    "INSERT INTO archive_project_links "
                    "(integrated_project_id, workspace_id, archive_project_uuid) "
                    "VALUES (?, ?, ?)",
                    (
                        integrated_project_id,
                        selected_workspace_id,
                        selected_archive_uuid,
                    ),
                )
            if selected_novel_slug is not None:
                connection.execute(
                    "INSERT INTO novel_project_links "
                    "(integrated_project_id, novel_slug) "
                    "VALUES (?, ?)",
                    (integrated_project_id, selected_novel_slug),
                )
            return self._get_project(connection, integrated_project_id)

    def attach_archive(
        self,
        integrated_project_id: str,
        workspace_id: str,
        archive_project_uuid: str,
    ) -> IntegratedProject:
        """Attach an Archive reference to an existing integrated identity."""
        selected_id = _validate_uuid(integrated_project_id, "integrated_project_id")
        selected_workspace_id = _validate_uuid(workspace_id, "workspace_id")
        selected_archive_uuid = _validate_uuid(
            archive_project_uuid, "archive_project_uuid"
        )
        with self._write_connection() as connection:
            project = self._get_project(connection, selected_id)
            if project.archive_workspace_id is not None:
                if (
                    project.archive_workspace_id == selected_workspace_id
                    and project.archive_project_uuid == selected_archive_uuid
                ):
                    return project
                raise RegistryConflictError(
                    "integrated project already has a different Archive reference"
                )

            workspace = connection.execute(
                "SELECT 1 FROM archive_workspaces WHERE workspace_id = ?",
                (selected_workspace_id,),
            ).fetchone()
            if workspace is None:
                raise ArchiveWorkspaceNotFoundError("archive workspace not found")
            collision = connection.execute(
                "SELECT integrated_project_id FROM archive_project_links "
                "WHERE workspace_id = ? AND archive_project_uuid = ?",
                (selected_workspace_id, selected_archive_uuid),
            ).fetchone()
            if collision is not None:
                raise RegistryConflictError("Archive reference is already linked")

            connection.execute(
                "INSERT INTO archive_project_links "
                "(integrated_project_id, workspace_id, archive_project_uuid) "
                "VALUES (?, ?, ?)",
                (selected_id, selected_workspace_id, selected_archive_uuid),
            )
            self._touch_project(connection, project)
            return self._get_project(connection, selected_id)

    def attach_novel(
        self, integrated_project_id: str, novel_slug: str
    ) -> IntegratedProject:
        """Attach a Novel slug to an existing integrated identity."""
        selected_id = _validate_uuid(integrated_project_id, "integrated_project_id")
        selected_novel_slug = _validate_novel_slug(novel_slug)
        with self._write_connection() as connection:
            project = self._get_project(connection, selected_id)
            if project.novel_slug is not None:
                if project.novel_slug == selected_novel_slug:
                    return project
                raise RegistryConflictError(
                    "integrated project already has a different Novel reference"
                )

            collision = connection.execute(
                "SELECT integrated_project_id FROM novel_project_links "
                "WHERE novel_slug = ?",
                (selected_novel_slug,),
            ).fetchone()
            if collision is not None:
                raise RegistryConflictError("Novel slug is already linked")

            connection.execute(
                "INSERT INTO novel_project_links(integrated_project_id, novel_slug) "
                "VALUES (?, ?)",
                (selected_id, selected_novel_slug),
            )
            self._touch_project(connection, project)
            return self._get_project(connection, selected_id)

    def get(self, integrated_project_id: str) -> IntegratedProject:
        selected_id = _validate_uuid(integrated_project_id, "integrated_project_id")
        with self._read_connection() as connection:
            return self._get_project(connection, selected_id)

    def list(self) -> tuple[IntegratedProject, ...]:
        with self._read_connection() as connection:
            rows = connection.execute(
                "SELECT integrated_project_id FROM integrated_projects "
                "ORDER BY integrated_project_id COLLATE BINARY"
            ).fetchall()
            return tuple(
                self._get_project(connection, str(row["integrated_project_id"]))
                for row in rows
            )

    def find_by_archive(
        self, workspace_id: str, archive_project_uuid: str
    ) -> IntegratedProject | None:
        selected_workspace_id = _validate_uuid(workspace_id, "workspace_id")
        selected_archive_uuid = _validate_uuid(
            archive_project_uuid, "archive_project_uuid"
        )
        with self._read_connection() as connection:
            row = connection.execute(
                "SELECT integrated_project_id FROM archive_project_links "
                "WHERE workspace_id = ? AND archive_project_uuid = ?",
                (selected_workspace_id, selected_archive_uuid),
            ).fetchone()
            if row is None:
                return None
            return self._get_project(connection, str(row["integrated_project_id"]))

    def find_by_novel(self, novel_slug: str) -> IntegratedProject | None:
        selected_novel_slug = _validate_novel_slug(novel_slug)
        with self._read_connection() as connection:
            row = connection.execute(
                "SELECT integrated_project_id FROM novel_project_links "
                "WHERE novel_slug = ?",
                (selected_novel_slug,),
            ).fetchone()
            if row is None:
                return None
            return self._get_project(connection, str(row["integrated_project_id"]))

    @contextmanager
    def _read_connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._open_connection(allow_create=False)
        try:
            self._assert_initialized(connection)
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _write_connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._open_connection(allow_create=False)
        try:
            self._assert_initialized(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        finally:
            connection.close()

    def _open_connection(self, *, allow_create: bool) -> sqlite3.Connection:
        if not allow_create and not self._database_path.is_file():
            raise RegistryNotInitializedError("integrated registry is not initialized")
        connection = sqlite3.connect(
            self._database_path,
            timeout=_BUSY_TIMEOUT_MS / 1_000,
        )
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
            if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
                raise RegistryError("SQLite foreign key enforcement is unavailable")
            return connection
        except Exception:
            connection.close()
            raise

    @staticmethod
    def _schema_version(connection: sqlite3.Connection) -> int:
        row = connection.execute("PRAGMA user_version").fetchone()
        return int(row[0])

    @staticmethod
    def _user_objects(connection: sqlite3.Connection) -> tuple[str, ...]:
        rows = connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type IN ('table', 'view', 'trigger', 'index') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        return tuple(str(row["name"]) for row in rows)

    @classmethod
    def _assert_initialized(cls, connection: sqlite3.Connection) -> None:
        version = cls._schema_version(connection)
        if version == 0:
            raise RegistryNotInitializedError("integrated registry is not initialized")
        if version != SCHEMA_VERSION:
            raise UnsupportedRegistrySchemaVersionError(
                f"unsupported registry schema version: {version}"
            )
        cls._validate_schema(connection)

    @classmethod
    def _validate_schema(cls, connection: sqlite3.Connection) -> None:
        actual_tables = {
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        if actual_tables != set(_EXPECTED_COLUMNS):
            raise RegistrySchemaError("registry tables do not match schema version 1")
        for table_name, expected_columns in _EXPECTED_COLUMNS.items():
            rows = connection.execute(f"PRAGMA table_info({table_name})").fetchall()
            actual_columns = tuple(str(row["name"]) for row in rows)
            if actual_columns != expected_columns:
                raise RegistrySchemaError(
                    f"registry table {table_name} does not match schema version 1"
                )

    @staticmethod
    def _create_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            """CREATE TABLE integrated_projects (
                integrated_project_id TEXT PRIMARY KEY NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )"""
        )
        connection.execute(
            """CREATE TABLE archive_workspaces (
                workspace_id TEXT PRIMARY KEY NOT NULL,
                root_path TEXT NOT NULL UNIQUE
            )"""
        )
        connection.execute(
            """CREATE TABLE archive_project_links (
                integrated_project_id TEXT PRIMARY KEY NOT NULL
                    REFERENCES integrated_projects(integrated_project_id)
                    ON DELETE CASCADE,
                workspace_id TEXT NOT NULL
                    REFERENCES archive_workspaces(workspace_id)
                    ON DELETE RESTRICT,
                archive_project_uuid TEXT NOT NULL,
                UNIQUE(workspace_id, archive_project_uuid)
            )"""
        )
        connection.execute(
            """CREATE TABLE novel_project_links (
                integrated_project_id TEXT PRIMARY KEY NOT NULL
                    REFERENCES integrated_projects(integrated_project_id)
                    ON DELETE CASCADE,
                novel_slug TEXT NOT NULL UNIQUE
            )"""
        )

    @staticmethod
    def _get_project(
        connection: sqlite3.Connection, integrated_project_id: str
    ) -> IntegratedProject:
        row = connection.execute(
            """SELECT p.integrated_project_id, p.created_at, p.updated_at,
                      a.workspace_id AS archive_workspace_id,
                      a.archive_project_uuid,
                      n.novel_slug
               FROM integrated_projects AS p
               LEFT JOIN archive_project_links AS a
                 ON a.integrated_project_id = p.integrated_project_id
               LEFT JOIN novel_project_links AS n
                 ON n.integrated_project_id = p.integrated_project_id
               WHERE p.integrated_project_id = ?""",
            (integrated_project_id,),
        ).fetchone()
        if row is None:
            raise RegistryNotFoundError("integrated project not found")
        return IntegratedProject(
            integrated_project_id=str(row["integrated_project_id"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            archive_workspace_id=(
                None
                if row["archive_workspace_id"] is None
                else str(row["archive_workspace_id"])
            ),
            archive_project_uuid=(
                None
                if row["archive_project_uuid"] is None
                else str(row["archive_project_uuid"])
            ),
            novel_slug=None if row["novel_slug"] is None else str(row["novel_slug"]),
        )

    @staticmethod
    def _touch_project(
        connection: sqlite3.Connection, project: IntegratedProject
    ) -> None:
        previous = datetime.fromisoformat(project.updated_at.replace("Z", "+00:00"))
        now = datetime.now(UTC)
        if now <= previous:
            now = previous + timedelta(microseconds=1)
        connection.execute(
            "UPDATE integrated_projects SET updated_at = ? "
            "WHERE integrated_project_id = ?",
            (_format_timestamp(now), project.integrated_project_id),
        )


def _normalize_root_path(root_path: str | os.PathLike[str]) -> str:
    raw_path = os.fspath(root_path)
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
        raise ValueError("root_path must be a non-empty text path")
    normalized = os.path.normcase(os.path.abspath(os.path.normpath(raw_path)))
    if not os.path.isabs(normalized):
        raise ValueError("root_path must normalize to an absolute path")
    return normalized


def _validate_uuid(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a canonical UUID")
    try:
        canonical = str(UUID(value))
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a canonical UUID") from exc
    if canonical != value:
        raise ValueError(f"{field_name} must be a canonical UUID")
    return value


def _validate_novel_slug(novel_slug: str) -> str:
    if (
        not isinstance(novel_slug, str)
        or _NOVEL_SLUG_PATTERN.fullmatch(novel_slug) is None
    ):
        raise ValueError("novel_slug is invalid")
    return novel_slug


def _utc_timestamp() -> str:
    return _format_timestamp(datetime.now(UTC))


def _format_timestamp(value: datetime) -> str:
    return (
        value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    )
