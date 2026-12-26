from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status
from novel_core.integrated_project_registry import (
    ArchiveWorkspaceNotFoundError,
    IntegratedProject,
    IntegratedProjectRegistry,
    RegistryNotInitializedError,
)

from novel_api.integrated_project_registry_service import (
    ArchiveGatewayUnavailableError,
    ArchiveProjectMissingError,
    ArchiveReferenceError,
    ArchiveWorkspaceIdentityMismatchError,
    IntegratedProjectConflictError,
    IntegratedProjectInputError,
    IntegratedProjectNotFoundError,
    IntegratedProjectRegistryService,
    IntegratedProjectScopeError,
    NovelProjectDegradedError,
    NovelProjectNotFoundError,
)
from novel_api.project_registry import ProjectRegistry
from novel_api.schemas.common import ErrorEnvelope
from novel_api.schemas.integrated_projects import (
    ArchiveWorkspaceMoveRequest,
    ArchiveWorkspaceMoveResponse,
    IntegratedProjectAttachArchiveRequest,
    IntegratedProjectAttachNovelRequest,
    IntegratedProjectCreateRequest,
    IntegratedProjectListResponse,
    IntegratedProjectResponse,
)

router = APIRouter(prefix="/api/v1/integrated-projects", tags=["integrated-projects"])
_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorEnvelope, "description": "Invalid input"},
    404: {"model": ErrorEnvelope, "description": "Reference not found"},
    409: {"model": ErrorEnvelope, "description": "Reference conflict or scope error"},
    422: {"model": ErrorEnvelope, "description": "Request schema validation failed"},
    503: {
        "model": ErrorEnvelope,
        "description": "Registry or Archive gateway unavailable",
    },
}


def _service(request: Request) -> IntegratedProjectRegistryService:
    registry = IntegratedProjectRegistry(request.app.state.settings.data_root)
    try:
        registry.list()
    except RegistryNotInitializedError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="INTEGRATED_PROJECT_REGISTRY_UNAVAILABLE",
        ) from error
    gateway = request.app.state.integrated_project_archive_gateway
    return IntegratedProjectRegistryService(
        registry,
        ProjectRegistry(request.app.state.settings.data_root),
        archive_gateway=gateway,
    )


def _run[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except IntegratedProjectInputError as error:
        raise HTTPException(status_code=400, detail="VALIDATION_ERROR") from error
    except ArchiveGatewayUnavailableError as error:
        raise HTTPException(
            status_code=503, detail="ARCHIVE_GATEWAY_UNAVAILABLE"
        ) from error
    except (
        IntegratedProjectNotFoundError,
        NovelProjectNotFoundError,
        ArchiveWorkspaceNotFoundError,
        ArchiveProjectMissingError,
    ) as error:
        raise HTTPException(status_code=404, detail="NOT_FOUND") from error
    except (
        IntegratedProjectConflictError,
        IntegratedProjectScopeError,
        NovelProjectDegradedError,
        ArchiveWorkspaceIdentityMismatchError,
    ) as error:
        raise HTTPException(status_code=409, detail="DEPENDENCY_CONFLICT") from error
    except ArchiveReferenceError as error:
        raise HTTPException(status_code=409, detail="DEPENDENCY_CONFLICT") from error


def _response(project: IntegratedProject) -> IntegratedProjectResponse:
    return IntegratedProjectResponse(
        integrated_project_id=UUID(project.integrated_project_id),
        novel_slug=project.novel_slug,
        archive_workspace_id=(
            None
            if project.archive_workspace_id is None
            else UUID(project.archive_workspace_id)
        ),
        archive_project_uuid=(
            None
            if project.archive_project_uuid is None
            else UUID(project.archive_project_uuid)
        ),
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


@router.post(
    "/archive-workspaces/{workspace_id}/move",
    response_model=ArchiveWorkspaceMoveResponse,
    responses=_ERROR_RESPONSES,
)
def move_archive_workspace(
    request: Request,
    workspace_id: UUID,
    body: ArchiveWorkspaceMoveRequest,
) -> ArchiveWorkspaceMoveResponse:
    _run(
        lambda: _service(request).move_archive_workspace(
            str(workspace_id), body.archive_root_path
        )
    )
    return ArchiveWorkspaceMoveResponse(archive_workspace_id=workspace_id)


@router.get(
    "",
    response_model=IntegratedProjectListResponse,
    responses=_ERROR_RESPONSES,
)
def list_integrated_projects(request: Request) -> IntegratedProjectListResponse:
    projects = _run(lambda: _service(request).list())
    return IntegratedProjectListResponse(
        projects=[_response(item) for item in projects]
    )


@router.get(
    "/{integrated_project_id}",
    response_model=IntegratedProjectResponse,
    responses=_ERROR_RESPONSES,
)
def get_integrated_project(
    request: Request, integrated_project_id: UUID
) -> IntegratedProjectResponse:
    project = _run(lambda: _service(request).get(str(integrated_project_id)))
    return _response(project)


@router.post(
    "",
    response_model=IntegratedProjectResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_ERROR_RESPONSES,
    description=(
        "Creates an integrated project or returns the existing identity for the "
        "same references. Idempotent repeat requests retain status 201."
    ),
)
def create_integrated_project(
    request: Request, body: IntegratedProjectCreateRequest
) -> IntegratedProjectResponse:
    project = _run(
        lambda: _service(request).register_project(
            novel_slug=body.novel_slug,
            archive_root_path=body.archive_root_path,
            archive_project_uuid=(
                None
                if body.archive_project_uuid is None
                else str(body.archive_project_uuid)
            ),
        )
    )
    return _response(project)


@router.post(
    "/{integrated_project_id}/attach-novel",
    response_model=IntegratedProjectResponse,
    responses=_ERROR_RESPONSES,
)
def attach_novel(
    request: Request,
    integrated_project_id: UUID,
    body: IntegratedProjectAttachNovelRequest,
) -> IntegratedProjectResponse:
    project = _run(
        lambda: _service(request).attach_novel(
            str(integrated_project_id), body.novel_slug
        )
    )
    return _response(project)


@router.post(
    "/{integrated_project_id}/attach-archive",
    response_model=IntegratedProjectResponse,
    responses=_ERROR_RESPONSES,
)
def attach_archive(
    request: Request,
    integrated_project_id: UUID,
    body: IntegratedProjectAttachArchiveRequest,
) -> IntegratedProjectResponse:
    project = _run(
        lambda: _service(request).attach_archive(
            str(integrated_project_id),
            body.archive_root_path,
            str(body.archive_project_uuid),
        )
    )
    return _response(project)
