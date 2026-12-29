"""Novel-owned source snapshot capture, read, adoption, and history routes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Query, Request

from novel_api.routes.integrated_archive_common import (
    ERROR_RESPONSES,
    application_service,
    prefix,
    response,
    run,
)
from novel_api.schemas.integrated_archive import (
    ArchiveResultResponse,
    SourceSnapshotAdoptRequest,
    SourceSnapshotCaptureRequest,
)
from novel_api.serialization import serialize_value

router = APIRouter(prefix=prefix(), tags=["integrated-archive-snapshots"])


@router.post(
    "/source-snapshots",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def capture_source_snapshot(
    request: Request,
    integrated_project_id: UUID,
    body: SourceSnapshotCaptureRequest,
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    reader = run(lambda: service.restore())
    connection, snapshots = run(lambda: service.snapshot_service(readonly=False))
    try:
        result = run(
            lambda: snapshots.capture(
                reader,
                integrated_project_id=service.scope.integrated_project_id,
                novel_slug=str(service.scope.project.novel_slug),
                restore_id=body.restore_id,
                restore_revision=body.restore_revision,
                episode_id=body.episode_id,
            )
        )
    finally:
        connection.close()
    return ArchiveResultResponse.model_validate(
        response(service, _snapshot_metadata(result))
    )


@router.get(
    "/source-snapshots",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def list_source_snapshots(
    request: Request,
    integrated_project_id: UUID,
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(
        lambda: application_service(
            request, integrated_project_id, require_archive=False
        )
    )
    connection, snapshots = run(lambda: service.snapshot_service(readonly=True))
    try:
        total, items = run(
            lambda: snapshots.list_snapshots(
                integrated_project_id=service.scope.integrated_project_id,
                limit=limit,
                offset=offset,
            )
        )
        result = {
            "total": total,
            "items": [_snapshot_metadata(item) for item in items],
        }
    finally:
        connection.close()
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/source-snapshots/{snapshot_id}/content",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
    description="Uses NovelExport v1 paging with bounded item and UTF-8 byte budgets.",
)
def get_source_snapshot_content_page(
    request: Request,
    integrated_project_id: UUID,
    snapshot_id: UUID,
    item_offset: int = Query(default=0, ge=0),
    body_offset: int = Query(default=0, ge=0),
    item_limit: int = Query(default=50, ge=1, le=50),
    byte_budget: int = Query(default=48_000, ge=1024, le=61_440),
) -> ArchiveResultResponse:
    service = run(
        lambda: application_service(
            request, integrated_project_id, require_archive=False
        )
    )
    connection, snapshots = run(lambda: service.snapshot_service(readonly=True))
    try:
        page = run(
            lambda: snapshots.content_page(
                str(snapshot_id),
                integrated_project_id=service.scope.integrated_project_id,
                item_offset=item_offset,
                body_offset=body_offset,
                item_limit=item_limit,
                byte_budget=byte_budget,
            )
        )
    finally:
        connection.close()
    return ArchiveResultResponse.model_validate(response(service, page))


@router.get(
    "/source-snapshots/{snapshot_id}",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def get_source_snapshot(
    request: Request, integrated_project_id: UUID, snapshot_id: UUID
) -> ArchiveResultResponse:
    service = run(
        lambda: application_service(
            request, integrated_project_id, require_archive=False
        )
    )
    connection, snapshots = run(lambda: service.snapshot_service(readonly=True))
    try:
        result = run(
            lambda: snapshots.get_snapshot(
                str(snapshot_id),
                integrated_project_id=service.scope.integrated_project_id,
            )
        )
    finally:
        connection.close()
    return ArchiveResultResponse.model_validate(
        response(service, _snapshot_metadata(result))
    )


@router.post(
    "/source-snapshots/{snapshot_id}/adopt",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def adopt_source_snapshot(
    request: Request,
    integrated_project_id: UUID,
    snapshot_id: UUID,
    body: SourceSnapshotAdoptRequest,
) -> ArchiveResultResponse:
    service = run(
        lambda: application_service(
            request, integrated_project_id, require_archive=False
        )
    )
    connection, snapshots = run(lambda: service.snapshot_service(readonly=False))
    try:
        result = run(
            lambda: snapshots.adopt(
                str(snapshot_id),
                integrated_project_id=service.scope.integrated_project_id,
                novel_slug=str(service.scope.project.novel_slug),
                episode_id=body.episode_id,
                expected_draft_id=body.expected_draft_id,
                expected_revision=body.expected_revision,
                reason=body.reason,
                html=body.html,
                metadata_updates=body.metadata_updates,
                source_agent=body.source_agent,
            )
        )
    finally:
        connection.close()
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/source-adoptions",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def list_source_adoptions(
    request: Request,
    integrated_project_id: UUID,
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(
        lambda: application_service(
            request, integrated_project_id, require_archive=False
        )
    )
    connection, snapshots = run(lambda: service.snapshot_service(readonly=True))
    try:
        result = run(
            lambda: snapshots.list_adoptions(
                integrated_project_id=service.scope.integrated_project_id,
                limit=limit,
                offset=offset,
            )
        )
    finally:
        connection.close()
    return ArchiveResultResponse.model_validate(response(service, result))


def _snapshot_metadata(snapshot: object) -> dict[str, object]:
    value = serialize_value(snapshot)
    if not isinstance(value, dict):
        raise TypeError("source snapshot did not serialize to an object")
    value.pop("content", None)
    return value
