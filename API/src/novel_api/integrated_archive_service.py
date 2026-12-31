"""Project-scoped application boundary for integrated Archive operations."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from novel_core.config import DatabaseConfig
from novel_core.database import (
    default_migration_dir,
    open_database,
    open_database_readonly,
)
from novel_core.integrated_project_registry import (
    ArchiveWorkspace,
    ArchiveWorkspaceNotFoundError,
    IntegratedProject,
    IntegratedProjectRegistry,
    RegistryNotFoundError,
    RegistryNotInitializedError,
)
from novel_core.internal_archive_classification import (
    InternalArchiveClassificationService,
)
from novel_core.internal_archive_curation import InternalArchiveCurationService
from novel_core.internal_archive_episode_restore import (
    InternalArchiveEpisodeRestoreService,
)
from novel_core.internal_archive_post_parse_store import InternalArchivePostParseStore
from novel_core.internal_archive_semantic_tasks import (
    InternalArchiveSemanticTaskService,
)
from novel_core.internal_archive_source_snapshot import (
    InternalArchiveSourceSnapshotService,
)
from novel_core.internal_archive_source_store import (
    InternalArchiveSourceStore,
    internal_archive_workspace_path,
)
from novel_core.repositories.work_repository import WorkRepository

from novel_api.integrated_project_archive_gateway import (
    ArchiveProjectIdentityError,
)
from novel_api.integrated_project_registry_service import (
    ArchiveGatewayUnavailableError,
    ArchiveProjectResolution,
    ArchiveReadOnlyGateway,
    ArchiveReferenceError,
)
from novel_api.project_registry import ProjectNotFoundError, ProjectRegistry

_SOURCE_STORE_API_SUPPORTED_SCHEMA_VERSIONS = frozenset({3, 4})


class IntegratedArchiveScopeError(RuntimeError):
    """An integrated identity does not own the requested Archive or Novel scope."""


class ArchiveInitializationRequiredError(RuntimeError):
    """An explicit initialization or schema upgrade is required before use."""


class NovelDatabaseScopeMismatchError(RuntimeError):
    """The opened story database does not own its Registry Novel slug."""


@dataclass(frozen=True, slots=True)
class IntegratedArchiveScope:
    project: IntegratedProject
    workspace: ArchiveWorkspace | None
    archive: ArchiveProjectResolution | None

    @property
    def integrated_project_id(self) -> str:
        return self.project.integrated_project_id

    @property
    def workspace_id(self) -> str:
        if self.project.archive_workspace_id is None:
            raise IntegratedArchiveScopeError("Archive workspace is not attached")
        return self.project.archive_workspace_id

    @property
    def project_uuid(self) -> str:
        if self.project.archive_project_uuid is None:
            raise IntegratedArchiveScopeError("Archive project is not attached")
        return self.project.archive_project_uuid


class IntegratedArchiveApplicationService:
    """Resolve registry scope once and open only owner-selected databases."""

    def __init__(
        self,
        data_root: Path,
        integrated_project_id: str,
        *,
        archive_gateway: ArchiveReadOnlyGateway | None,
        archive_source_file_roots: tuple[Path, ...] = (),
        require_archive: bool = True,
    ) -> None:
        self.data_root = data_root
        self.registry = IntegratedProjectRegistry(data_root)
        try:
            project = self.registry.get(integrated_project_id)
        except RegistryNotInitializedError as error:
            raise ArchiveGatewayUnavailableError(
                "integrated project registry is not initialized"
            ) from error
        except (RegistryNotFoundError, ValueError) as error:
            raise IntegratedArchiveScopeError(
                "integrated project was not found"
            ) from error

        workspace: ArchiveWorkspace | None = None
        resolution: ArchiveProjectResolution | None = None
        if require_archive:
            if (
                project.archive_workspace_id is None
                or project.archive_project_uuid is None
            ):
                raise IntegratedArchiveScopeError(
                    "integrated project has no Archive project"
                )
            try:
                workspace = self.registry.get_workspace(project.archive_workspace_id)
            except (ArchiveWorkspaceNotFoundError, ValueError) as error:
                raise IntegratedArchiveScopeError(
                    "Archive workspace was not found"
                ) from error
            if archive_gateway is None:
                raise ArchiveGatewayUnavailableError(
                    "Archive workspace roots are not configured"
                )
            try:
                resolution = archive_gateway.resolve_project(
                    Path(workspace.root_path), project.archive_project_uuid
                )
            except ArchiveProjectIdentityError as error:
                raise IntegratedArchiveScopeError(
                    "Archive project identity was not found"
                ) from error
            except ArchiveReferenceError as error:
                raise IntegratedArchiveScopeError(
                    "Archive project is outside its allowed workspace scope"
                ) from error

        self.scope = IntegratedArchiveScope(project, workspace, resolution)
        self.archive_source_file_roots = archive_source_file_roots
        self.root: Path | None = None
        if require_archive:
            self.root = internal_archive_workspace_path(
                data_root, self.scope.workspace_id
            )

    def require_internal_workspace(self) -> Path:
        if self.root is None:
            raise IntegratedArchiveScopeError("Archive workspace is not attached")
        path = self.root
        database_path = path / "source-store.sqlite3"
        if (
            path.is_symlink()
            or not path.is_dir()
            or database_path.is_symlink()
            or not database_path.is_file()
        ):
            raise ArchiveInitializationRequiredError(
                "the internal Archive source store is not initialized"
            )
        try:
            with closing(
                sqlite3.connect(f"{database_path.as_uri()}?mode=ro", uri=True)
            ) as connection:
                version = connection.execute("PRAGMA user_version").fetchone()
        except sqlite3.DatabaseError as error:
            raise ArchiveInitializationRequiredError(
                "the internal Archive source store schema is unavailable"
            ) from error
        # This probe stays read-only. Writable source-store open applies the
        # supported v3-to-v4 migration after this compatibility check.
        if (
            version is None
            or version[0] not in _SOURCE_STORE_API_SUPPORTED_SCHEMA_VERSIONS
        ):
            raise ArchiveInitializationRequiredError(
                "the internal Archive source store requires explicit initialization"
            )
        return path

    def initialize(self) -> tuple[str, ...]:
        if self.root is None:
            raise IntegratedArchiveScopeError("Archive workspace is not attached")
        InternalArchiveSourceStore.initialize(
            self.root, workspace_id=self.scope.workspace_id
        )
        InternalArchivePostParseStore.initialize(self.root)
        InternalArchiveClassificationService.initialize(self.root)
        InternalArchiveSemanticTaskService.initialize(self.root)
        InternalArchiveCurationService.initialize(self.root)
        InternalArchiveEpisodeRestoreService.initialize(self.root)
        return (
            "source-store",
            "post-parse",
            "classification",
            "semantic-tasks",
            "curation",
            "episode-restore",
        )

    def source_store(self) -> InternalArchiveSourceStore:
        return InternalArchiveSourceStore.open(self.require_internal_workspace())

    def parse_store(self) -> InternalArchivePostParseStore:
        return InternalArchivePostParseStore.open(self.require_internal_workspace())

    def classification(self) -> InternalArchiveClassificationService:
        return InternalArchiveClassificationService.open(
            self.require_internal_workspace()
        )

    def semantic(self) -> InternalArchiveSemanticTaskService:
        return InternalArchiveSemanticTaskService.open(
            self.require_internal_workspace()
        )

    def curation(self) -> InternalArchiveCurationService:
        return InternalArchiveCurationService.open(self.require_internal_workspace())

    def restore(self) -> InternalArchiveEpisodeRestoreService:
        return InternalArchiveEpisodeRestoreService.open(
            self.require_internal_workspace()
        )

    def validate_novel_database(
        self, *, readonly: bool
    ) -> tuple[Path, sqlite3.Connection]:
        novel_slug = self.scope.project.novel_slug
        if novel_slug is None:
            raise IntegratedArchiveScopeError("Novel project is not attached")
        try:
            project_dir = ProjectRegistry(self.data_root).resolve_path(novel_slug)
        except (ProjectNotFoundError, ValueError) as error:
            raise IntegratedArchiveScopeError(
                "Registry Novel project was not found"
            ) from error
        database_config = DatabaseConfig(
            db_path=project_dir / "story.db",
            migration_dir=default_migration_dir(),
        )
        connection = open_database_readonly(database_config)
        work = WorkRepository(connection).get()
        if work is None or work.slug != novel_slug:
            connection.close()
            raise NovelDatabaseScopeMismatchError(
                "story.db work.slug does not match the Registry Novel slug"
            )
        if not readonly:
            connection.close()
            connection = open_database(database_config)
            work = WorkRepository(connection).get()
            if work is None or work.slug != novel_slug:
                connection.close()
                raise NovelDatabaseScopeMismatchError(
                    "story.db work.slug does not match the Registry Novel slug"
                )
        return project_dir, connection

    def snapshot_service(
        self, *, readonly: bool
    ) -> tuple[sqlite3.Connection, InternalArchiveSourceSnapshotService]:
        _project_dir, connection = self.validate_novel_database(readonly=readonly)
        return connection, InternalArchiveSourceSnapshotService(
            connection, self.registry
        )

    def source_root(self, root_index: int) -> Path:
        if (
            not isinstance(root_index, int)
            or isinstance(root_index, bool)
            or not 0 <= root_index < len(self.archive_source_file_roots)
        ):
            raise ValueError("source_root_index is not configured")
        try:
            root = (
                self.archive_source_file_roots[root_index]
                .expanduser()
                .resolve(strict=True)
            )
        except (OSError, RuntimeError) as error:
            raise ValueError("configured source root is unavailable") from error
        if not root.is_dir():
            raise ValueError("configured source root is not a directory")
        return root


def create_archive_application_service(
    data_root: Path,
    integrated_project_id: UUID,
    *,
    archive_gateway: ArchiveReadOnlyGateway | None,
    archive_source_file_roots: tuple[Path, ...],
    require_archive: bool = True,
) -> IntegratedArchiveApplicationService:
    return IntegratedArchiveApplicationService(
        data_root,
        str(integrated_project_id),
        archive_gateway=archive_gateway,
        archive_source_file_roots=archive_source_file_roots,
        require_archive=require_archive,
    )
