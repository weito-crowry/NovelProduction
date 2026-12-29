"""Source acquisition, discovery, parsing, and bounded source reads."""

from __future__ import annotations

from pathlib import Path, PureWindowsPath
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from novel_core.internal_archive_http_acquisition import acquire_http_url
from novel_core.internal_archive_local_file_acquisition import acquire_local_file
from novel_core.internal_archive_post_parser import InternalArchivePostParser
from novel_core.internal_archive_site_acquisition import acquire_site_sources

from novel_api.routes.integrated_archive_common import (
    ERROR_RESPONSES,
    application_service,
    prefix,
    response,
    run,
)
from novel_api.schemas.integrated_archive import (
    ArchiveInitializationResponse,
    ArchiveResultResponse,
    HttpAcquireRequest,
    LocalAcquireRequest,
    ParseCaptureRequest,
    SiteDiscoveryRequest,
)

router = APIRouter(prefix=prefix(), tags=["integrated-archive-sources"])


@router.post(
    "/initialize",
    response_model=ArchiveInitializationResponse,
    responses=ERROR_RESPONSES,
    summary="Explicitly initialize internal Archive stores",
)
def initialize_archive(
    request: Request, integrated_project_id: UUID
) -> ArchiveInitializationResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    stores = run(service.initialize)
    return ArchiveInitializationResponse(
        integrated_project_id=integrated_project_id,
        workspace_id=UUID(service.scope.workspace_id),
        project_uuid=UUID(service.scope.project_uuid),
        initialized_stores=stores,
    )


@router.get("/sources", response_model=ArchiveResultResponse, responses=ERROR_RESPONSES)
def list_sources(
    request: Request,
    integrated_project_id: UUID,
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.source_store().list_sources(
            limit=limit,
            offset=offset,
            owner_project_uuid=service.scope.project_uuid,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/sources/{source_id}",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def get_source(
    request: Request, integrated_project_id: UUID, source_id: UUID
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    source = run(
        lambda: service.source_store().get_source(
            str(source_id), owner_project_uuid=service.scope.project_uuid
        )
    )
    if source is None:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return ArchiveResultResponse.model_validate(response(service, source))


@router.get(
    "/captures", response_model=ArchiveResultResponse, responses=ERROR_RESPONSES
)
def list_captures(
    request: Request,
    integrated_project_id: UUID,
    source_id: UUID | None = None,
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.source_store().list_captures(
            source_id=None if source_id is None else str(source_id),
            limit=limit,
            offset=offset,
            owner_project_uuid=service.scope.project_uuid,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/captures/{capture_id}",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def get_capture(
    request: Request, integrated_project_id: UUID, capture_id: int
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    record = run(
        lambda: service.source_store().get_capture(
            capture_id, owner_project_uuid=service.scope.project_uuid
        )
    )
    if record is None:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return ArchiveResultResponse.model_validate(response(service, record))


@router.get(
    "/captures/{capture_id}/raw",
    responses=ERROR_RESPONSES,
    response_class=Response,
    summary="Read one verified raw artifact (up to the CORE 32 MiB limit)",
)
def get_capture_raw(
    request: Request, integrated_project_id: UUID, capture_id: int
) -> Response:
    service = run(lambda: application_service(request, integrated_project_id))
    record = run(
        lambda: service.source_store().get_capture(
            capture_id, owner_project_uuid=service.scope.project_uuid
        )
    )
    if record is None:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    content = run(
        lambda: service.source_store().read_raw(record.capture.artifact.sha256)
    )
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={"Content-Length": str(len(content))},
    )


@router.post(
    "/sources/acquire-http",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def acquire_http_source(
    request: Request, integrated_project_id: UUID, body: HttpAcquireRequest
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: acquire_http_url(
            body.url,
            service.source_store(),
            owner_project_uuid=service.scope.project_uuid,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.post(
    "/sources/acquire-local",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def acquire_local_source(
    request: Request, integrated_project_id: UUID, body: LocalAcquireRequest
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))

    def acquire() -> object:
        relative = Path(body.relative_path)
        windows = PureWindowsPath(body.relative_path)
        if (
            relative.is_absolute()
            or windows.is_absolute()
            or windows.drive
            or any(part in {"", ".", ".."} for part in relative.parts)
            or "\x00" in body.relative_path
        ):
            raise ValueError("relative_path must remain under a configured source root")
        root = service.source_root(body.source_root_index)
        return acquire_local_file(
            root / relative,
            service.source_store(),
            allowed_root=root,
            owner_project_uuid=service.scope.project_uuid,
        )

    result = run(acquire)
    return ArchiveResultResponse.model_validate(response(service, result))


@router.post(
    "/sources/discover",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
    description=(
        "Discovers only supported site links and acquires targets through the CORE "
        "HTTP implementation, preserving SSRF, redirect, and byte limits."
    ),
)
def discover_site_sources(
    request: Request, integrated_project_id: UUID, body: SiteDiscoveryRequest
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: acquire_site_sources(
            tuple(body.seed_urls),
            service.source_store(),
            max_targets=body.max_targets,
            owner_project_uuid=service.scope.project_uuid,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.post(
    "/captures/{capture_id}/parse",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def parse_capture(
    request: Request,
    integrated_project_id: UUID,
    capture_id: int,
    body: ParseCaptureRequest,
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    capture = run(
        lambda: service.source_store().get_capture(
            capture_id, owner_project_uuid=service.scope.project_uuid
        )
    )
    if capture is None:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    result = run(
        lambda: InternalArchivePostParser(
            service.source_store(), service.parse_store()
        ).parse_capture(capture_id, encoding_override=body.encoding_override)
    )
    return ArchiveResultResponse.model_validate(response(service, result.record))


@router.get(
    "/parse-runs", response_model=ArchiveResultResponse, responses=ERROR_RESPONSES
)
def list_parse_runs(
    request: Request,
    integrated_project_id: UUID,
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.parse_store().list_runs(
            limit=limit,
            offset=offset,
            owner_project_uuid=service.scope.project_uuid,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/parse-runs/{run_id}",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
    description=(
        "Post bodies use code-point paging; each page is at most 100 posts "
        "and 1000 characters per post."
    ),
)
def get_parse_run(
    request: Request,
    integrated_project_id: UUID,
    run_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    body_offset: int = Query(default=0, ge=0),
    body_chars: int = Query(default=1000, ge=0, le=1000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    page = run(
        lambda: service.parse_store().get_run_page(
            run_id,
            limit=limit,
            offset=offset,
            body_offset=body_offset,
            body_chars=body_chars,
            owner_project_uuid=service.scope.project_uuid,
        )
    )
    if page is None:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return ArchiveResultResponse.model_validate(response(service, page))
