"""Project-scoped author, matching, classification, and semantic task APIs."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Query, Request
from novel_core._internal_archive_classification_models import CapAlias

from novel_api.routes.integrated_archive_common import (
    ERROR_RESPONSES,
    application_service,
    prefix,
    response,
    run,
)
from novel_api.schemas.integrated_archive import (
    ArchiveResultResponse,
    AuthorIdentityCreateRequest,
    ClassificationRunCreateRequest,
    MatchingRunCreateRequest,
    SemanticResultsSubmitRequest,
    SemanticTaskCreateRequest,
)

router = APIRouter(prefix=prefix(), tags=["integrated-archive-classification"])


@router.post(
    "/author-identities",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def create_author_identity(
    request: Request,
    integrated_project_id: UUID,
    body: AuthorIdentityCreateRequest,
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    aliases = tuple(
        CapAlias(item.provider, item.board_key, item.exact_name, item.evidence)
        for item in body.cap_aliases
    )
    result = run(
        lambda: service.classification().create_author_identity(
            project_uuid=service.scope.project_uuid,
            label=body.label,
            configured_by=body.configured_by,
            evidence=body.evidence,
            trip_aliases=tuple(body.trip_aliases),
            cap_aliases=aliases,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/author-identities",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def list_author_identities(
    request: Request,
    integrated_project_id: UUID,
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.classification().store.list_author_identities(
            service.scope.project_uuid, limit=limit, offset=offset
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/author-identities/{identity_id}",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def get_author_identity(
    request: Request, integrated_project_id: UUID, identity_id: str
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.classification().store.get_author_identity(
            identity_id, service.scope.project_uuid
        )
    )
    if result is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return ArchiveResultResponse.model_validate(response(service, result))


@router.post(
    "/matching-runs",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def create_matching_run(
    request: Request,
    integrated_project_id: UUID,
    body: MatchingRunCreateRequest,
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.classification().create_match_run(
            project_uuid=service.scope.project_uuid,
            thread_parse_run_ids=tuple(body.thread_parse_run_ids),
            article_parse_run_ids=tuple(body.article_parse_run_ids),
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/matching-runs",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def list_matching_runs(
    request: Request,
    integrated_project_id: UUID,
    limit: int = Query(default=20, ge=1, le=20),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.classification().store.list_match_runs(
            service.scope.project_uuid, limit=limit, offset=offset
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/matching-runs/{run_id}",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def get_matching_run(
    request: Request, integrated_project_id: UUID, run_id: str
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.classification().get_match_run(
            service.scope.project_uuid, run_id
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.post(
    "/classification-runs",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def create_classification_run(
    request: Request,
    integrated_project_id: UUID,
    body: ClassificationRunCreateRequest,
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.classification().create_classification_run(
            project_uuid=service.scope.project_uuid,
            author_identity_id=body.author_identity_id,
            matching_run_id=body.matching_run_id,
            article_coverage=body.article_coverage,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/classification-runs",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def list_classification_runs(
    request: Request,
    integrated_project_id: UUID,
    limit: int = Query(default=20, ge=1, le=20),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.classification().store.list_classification_runs(
            service.scope.project_uuid, limit=limit, offset=offset
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/classification-runs/{run_id}",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def get_classification_run(
    request: Request, integrated_project_id: UUID, run_id: str
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.classification().get_classification_run(
            service.scope.project_uuid, run_id
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.post(
    "/semantic-tasks",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def create_semantic_tasks(
    request: Request,
    integrated_project_id: UUID,
    body: SemanticTaskCreateRequest,
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.semantic().create_tasks(
            project_uuid=service.scope.project_uuid,
            classification_run_id=body.classification_run_id,
            subject_keys=tuple(body.subject_keys),
            context_window=body.context_window,
            agent_profile=body.agent_profile,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/semantic-tasks",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def list_semantic_tasks(
    request: Request,
    integrated_project_id: UUID,
    classification_run_id: str,
    limit: int = Query(default=50, ge=1, le=50),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.semantic().list_tasks(
            service.scope.project_uuid,
            classification_run_id,
            limit=limit,
            offset=offset,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/semantic-tasks/{task_id}",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
    description="Each context body is limited to 1000 Unicode characters per page.",
)
def get_semantic_task(
    request: Request,
    integrated_project_id: UUID,
    task_id: int,
    classification_run_id: str,
    body_offset: int = Query(default=0, ge=0),
    body_chars: int = Query(default=1000, ge=0, le=1000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.semantic().get_task(
            service.scope.project_uuid,
            classification_run_id,
            task_id,
            body_offset=body_offset,
            body_chars=body_chars,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.post(
    "/semantic-results",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def submit_semantic_results(
    request: Request,
    integrated_project_id: UUID,
    body: SemanticResultsSubmitRequest,
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    submissions = tuple(item.model_dump(mode="json") for item in body.results)
    result = run(
        lambda: service.semantic().submit_results(
            project_uuid=service.scope.project_uuid,
            classification_run_id=body.classification_run_id,
            results=submissions,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/semantic-results",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def list_semantic_results(
    request: Request,
    integrated_project_id: UUID,
    classification_run_id: str,
    task_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=50),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.semantic().list_results(
            service.scope.project_uuid,
            classification_run_id,
            task_id=task_id,
            limit=limit,
            offset=offset,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))
