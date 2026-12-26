from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID

from novel_core.integrated_project_registry import (
    ArchiveWorkspaceNotFoundError as RegistryArchiveWorkspaceNotFoundError,
)
from novel_core.integrated_project_registry import (
    IntegratedProject,
    IntegratedProjectRegistry,
    RegistryConflictError,
    RegistryNotFoundError,
    RegistryScopeViolationError,
)

from novel_api.project_registry import ProjectNotFoundError, ProjectRegistry

_NOVEL_SLUG_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$", re.ASCII)


class IntegratedProjectServiceError(RuntimeError):
    """Base class for integration-service domain errors."""


class IntegratedProjectInputError(IntegratedProjectServiceError):
    """Raised when a request contains an invalid reference or identity."""


class IntegratedProjectScopeError(IntegratedProjectServiceError):
    """Raised when the requested operation does not match its reference scope."""


class IntegratedProjectConflictError(IntegratedProjectServiceError):
    """Raised when a reference is already claimed by another identity."""


class IntegratedProjectNotFoundError(IntegratedProjectServiceError):
    """Raised when the requested integrated identity or workspace is missing."""


class NovelProjectNotFoundError(IntegratedProjectServiceError):
    """Raised when the Novel project does not exist in ProjectRegistry."""


class NovelProjectDegradedError(IntegratedProjectServiceError):
    """Raised when an existing Novel project has degraded story database health."""


class ArchiveGatewayUnavailableError(IntegratedProjectServiceError):
    """Raised when Archive validation has no configured read-only gateway."""


class ArchiveReferenceError(IntegratedProjectServiceError):
    """Base class for Archive workspace and project validation failures."""


class ArchiveRootNotAllowedError(ArchiveReferenceError):
    """Raised when a workspace path falls outside configured allowed roots."""


class ArchiveWorkspaceMissingError(ArchiveReferenceError):
    """Raised when the requested path is not an existing Archive workspace."""


class ArchiveProjectMissingError(ArchiveReferenceError):
    """Raised when the requested UUID does not exist in the resolved workspace."""


class ArchiveGatewayContractError(ArchiveReferenceError):
    """Raised when the gateway returns a different or malformed identity."""


class ArchiveWorkspaceIdentityMismatchError(ArchiveReferenceError):
    """Raised when linked Archive identities resolve to different move targets."""


@dataclass(frozen=True, slots=True)
class ArchiveProjectResolution:
    root_path: Path
    archive_project_uuid: str


class ArchiveReadOnlyGateway(Protocol):
    """Resolve one existing project through its owner without performing writes."""

    def resolve_project(
        self, root_path: Path, archive_project_uuid: str
    ) -> ArchiveProjectResolution:
        """Enforce allowed roots, open Workspace read-only, and return its identity."""


class IntegratedProjectRegistryService:
    """Validate owned project references before writing only to the Registry DB."""

    def __init__(
        self,
        registry: IntegratedProjectRegistry,
        project_registry: ProjectRegistry,
        archive_gateway: ArchiveReadOnlyGateway | None = None,
    ) -> None:
        self._registry = registry
        self._project_registry = project_registry
        self._archive_gateway = archive_gateway

    def register_project(
        self,
        *,
        archive_root_path: Path | None = None,
        archive_project_uuid: str | None = None,
        novel_slug: str | None = None,
    ) -> IntegratedProject:
        has_archive_path = archive_root_path is not None
        has_archive_uuid = archive_project_uuid is not None
        if has_archive_path != has_archive_uuid:
            raise IntegratedProjectScopeError(
                "Archive path and project UUID must be supplied together"
            )
        if not has_archive_path and novel_slug is None:
            raise IntegratedProjectScopeError(
                "at least one project reference is required"
            )

        selected_novel_slug = None
        if novel_slug is not None:
            selected_novel_slug = self._validate_novel_project(novel_slug)
        if archive_root_path is None or archive_project_uuid is None:
            try:
                return self._registry.register_project(novel_slug=selected_novel_slug)
            except RegistryScopeViolationError as error:
                raise IntegratedProjectScopeError(str(error)) from error
            except RegistryConflictError as error:
                raise IntegratedProjectConflictError(str(error)) from error
            except ValueError as error:
                raise IntegratedProjectInputError(str(error)) from error

        resolved = self._resolve_archive_project(
            archive_root_path, archive_project_uuid
        )
        try:
            return self._registry.register_archive_project(
                resolved.root_path,
                resolved.archive_project_uuid,
                novel_slug=selected_novel_slug,
            )
        except RegistryScopeViolationError as error:
            raise IntegratedProjectScopeError(str(error)) from error
        except RegistryConflictError as error:
            raise IntegratedProjectConflictError(str(error)) from error
        except ValueError as error:
            raise IntegratedProjectInputError(str(error)) from error

    def attach_novel(
        self, integrated_project_id: str, novel_slug: str
    ) -> IntegratedProject:
        selected_novel_slug = self._validate_novel_project(novel_slug)
        try:
            return self._registry.attach_novel(
                integrated_project_id, selected_novel_slug
            )
        except RegistryConflictError as error:
            raise IntegratedProjectConflictError(str(error)) from error
        except RegistryNotFoundError as error:
            raise IntegratedProjectNotFoundError(str(error)) from error
        except ValueError as error:
            raise IntegratedProjectInputError(str(error)) from error

    def attach_archive(
        self,
        integrated_project_id: str,
        archive_root_path: Path,
        archive_project_uuid: str,
    ) -> IntegratedProject:
        resolved = self._resolve_archive_project(
            archive_root_path, archive_project_uuid
        )
        try:
            return self._registry.attach_archive_at_workspace(
                integrated_project_id,
                resolved.root_path,
                resolved.archive_project_uuid,
            )
        except RegistryConflictError as error:
            raise IntegratedProjectConflictError(str(error)) from error
        except RegistryArchiveWorkspaceNotFoundError as error:
            raise IntegratedProjectNotFoundError(str(error)) from error
        except RegistryNotFoundError as error:
            raise IntegratedProjectNotFoundError(str(error)) from error
        except ValueError as error:
            raise IntegratedProjectInputError(str(error)) from error

    def move_archive_workspace(self, workspace_id: str, new_root_path: Path) -> None:
        try:
            workspace = self._registry.get_workspace(workspace_id)
            linked = tuple(
                project
                for project in self._registry.list()
                if project.archive_workspace_id == workspace.workspace_id
            )
        except RegistryArchiveWorkspaceNotFoundError as error:
            raise IntegratedProjectNotFoundError(str(error)) from error
        except ValueError as error:
            raise IntegratedProjectInputError(str(error)) from error
        if not linked:
            raise IntegratedProjectScopeError(
                "a workspace without linked Archive projects cannot be moved"
            )

        resolutions = tuple(
            self._resolve_archive_project(new_root_path, project.archive_project_uuid)
            for project in linked
            if project.archive_project_uuid is not None
        )
        if not resolutions:
            raise IntegratedProjectScopeError("workspace has no Archive UUID to verify")
        canonical_root = resolutions[0].root_path
        if any(item.root_path != canonical_root for item in resolutions[1:]):
            raise ArchiveWorkspaceIdentityMismatchError(
                "linked Archive projects do not resolve to one workspace"
            )
        try:
            self._registry.move_workspace(workspace.workspace_id, canonical_root)
        except RegistryConflictError as error:
            raise IntegratedProjectConflictError(str(error)) from error
        except RegistryArchiveWorkspaceNotFoundError as error:
            raise IntegratedProjectNotFoundError(str(error)) from error
        except ValueError as error:
            raise IntegratedProjectInputError(str(error)) from error

    def get(self, integrated_project_id: str) -> IntegratedProject:
        try:
            return self._registry.get(integrated_project_id)
        except RegistryNotFoundError as error:
            raise IntegratedProjectNotFoundError(str(error)) from error
        except ValueError as error:
            raise IntegratedProjectInputError(str(error)) from error

    def list(self) -> tuple[IntegratedProject, ...]:
        return self._registry.list()

    def _validate_novel_project(self, novel_slug: str) -> str:
        if (
            not isinstance(novel_slug, str)
            or _NOVEL_SLUG_PATTERN.fullmatch(novel_slug) is None
        ):
            raise IntegratedProjectInputError("Novel slug is invalid")
        try:
            self._project_registry.resolve_path(novel_slug)
            summary = self._project_registry.get(novel_slug)
        except ProjectNotFoundError as error:
            raise NovelProjectNotFoundError("Novel project was not found") from error
        except ValueError as error:
            raise IntegratedProjectInputError("Novel slug is invalid") from error
        if summary.health != "ok":
            raise NovelProjectDegradedError("Novel project health is degraded")
        return novel_slug

    def _resolve_archive_project(
        self, root_path: Path, archive_project_uuid: str
    ) -> ArchiveProjectResolution:
        if self._archive_gateway is None:
            raise ArchiveGatewayUnavailableError(
                "Archive operations require a configured read-only gateway"
            )
        selected_uuid = _validate_archive_uuid(archive_project_uuid)
        try:
            resolved = self._archive_gateway.resolve_project(root_path, selected_uuid)
        except ArchiveReferenceError:
            raise
        if (
            not isinstance(resolved, ArchiveProjectResolution)
            or not isinstance(resolved.root_path, Path)
            or not resolved.root_path.is_absolute()
            or resolved.archive_project_uuid != selected_uuid
        ):
            raise ArchiveGatewayContractError(
                "Archive gateway returned an invalid project resolution"
            )
        return resolved


def _validate_archive_uuid(value: str) -> str:
    if not isinstance(value, str):
        raise IntegratedProjectInputError("Archive project UUID is invalid")
    try:
        canonical = str(UUID(value))
    except ValueError as error:
        raise IntegratedProjectInputError("Archive project UUID is invalid") from error
    if canonical != value:
        raise IntegratedProjectInputError("Archive project UUID is invalid")
    return value
