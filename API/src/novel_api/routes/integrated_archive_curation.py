"""Curation, manual matching, immutable restore, and bounded export APIs."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from novel_core._internal_archive_curation_models import (
    CurationDecisionOperation,
    CurationEvidenceRef,
    ManualMatchDecisionOperation,
    SemanticResultSelection,
)
from novel_core._internal_archive_episode_restore_models import (
    EpisodeArticleSelection,
    EpisodeDefinition,
    EpisodeItemSelection,
    EpisodeRestorePlan,
)
from novel_core.internal_archive_curation import InternalArchiveCurationService

from novel_api.integrated_archive_service import IntegratedArchiveApplicationService
from novel_api.routes.integrated_archive_common import (
    ERROR_RESPONSES,
    application_service,
    prefix,
    response,
    run,
)
from novel_api.schemas.integrated_archive import (
    ArchiveResultResponse,
    CurationCreateRequest,
    CurationDecisionsApplyRequest,
    CurationSnapshotCreateRequest,
    EpisodeRestoreCreateRequest,
    ManualMatchDecisionsApplyRequest,
)

router = APIRouter(prefix=prefix(), tags=["integrated-archive-curation"])


def _project_curation(
    service: IntegratedArchiveApplicationService, curation_id: str
) -> InternalArchiveCurationService:
    archive = run(lambda: service.curation())
    receipt = run(lambda: archive.store.get_receipt(curation_id))
    if receipt.project_uuid != service.scope.project_uuid:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return archive


@router.post(
    "/curations",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def create_curation(
    request: Request, integrated_project_id: UUID, body: CurationCreateRequest
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    selections = tuple(
        SemanticResultSelection(item.task_id, item.result_id, item.revision)
        for item in body.semantic_results
    )
    result = run(
        lambda: service.curation().create(
            project_uuid=service.scope.project_uuid,
            classification_run_id=body.classification_run_id,
            semantic_results=selections,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/curations",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def list_curations(
    request: Request,
    integrated_project_id: UUID,
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    result = run(
        lambda: service.curation().store.list_receipts(
            service.scope.project_uuid, limit=limit, offset=offset
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/curations/{curation_id}",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def get_curation(
    request: Request, integrated_project_id: UUID, curation_id: str
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    receipt = run(lambda: service.curation().store.get_receipt(curation_id))
    if receipt.project_uuid != service.scope.project_uuid:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return ArchiveResultResponse.model_validate(response(service, receipt))


@router.get(
    "/curations/{curation_id}/candidates",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def list_curation_candidates(
    request: Request,
    integrated_project_id: UUID,
    curation_id: str,
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    archive = _project_curation(service, curation_id)
    result = run(
        lambda: archive.list_candidates(curation_id, limit=limit, offset=offset)
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/curations/{curation_id}/candidates/{subject_key}/history",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def list_curation_decision_history(
    request: Request,
    integrated_project_id: UUID,
    curation_id: str,
    subject_key: str,
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    archive = run(lambda: service.curation())
    receipt = run(lambda: archive.store.get_receipt(curation_id))
    if receipt.project_uuid != service.scope.project_uuid:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    result = run(
        lambda: archive.store.list_decision_history(
            curation_id, subject_key, limit=limit, offset=offset
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.post(
    "/curations/{curation_id}/decisions",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def apply_curation_decisions(
    request: Request,
    integrated_project_id: UUID,
    curation_id: str,
    body: CurationDecisionsApplyRequest,
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    _project_curation(service, curation_id)
    operations = tuple(
        CurationDecisionOperation(
            operation.subject_key,
            operation.decision,
            operation.reason,
            tuple(
                CurationEvidenceRef(item.parse_run_id, item.post_ordinal)
                for item in operation.evidence_refs
            ),
        )
        for operation in body.operations
    )
    result = run(
        lambda: service.curation().apply_decisions(
            curation_id=curation_id,
            expected_revision=body.expected_revision,
            actor_label=body.actor_label,
            operations=operations,
        )
    )
    receipt = run(lambda: service.curation().store.get_receipt(curation_id))
    if receipt.project_uuid != service.scope.project_uuid:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return ArchiveResultResponse.model_validate(response(service, result))


@router.post(
    "/curations/{curation_id}/manual-match-decisions",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def apply_manual_match_decisions(
    request: Request,
    integrated_project_id: UUID,
    curation_id: str,
    body: ManualMatchDecisionsApplyRequest,
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    _project_curation(service, curation_id)
    operations = tuple(
        ManualMatchDecisionOperation(
            operation.article_parse_run_id,
            operation.article_post_ordinal,
            operation.candidate_ordinal,
            operation.subject_key,
            operation.decision,
            operation.reason,
            tuple(
                CurationEvidenceRef(item.parse_run_id, item.post_ordinal)
                for item in operation.evidence_refs
            ),
        )
        for operation in body.operations
    )
    result = run(
        lambda: service.curation().apply_manual_match_decisions(
            curation_id=curation_id,
            expected_revision=body.expected_revision,
            actor_label=body.actor_label,
            operations=operations,
        )
    )
    receipt = run(lambda: service.curation().store.get_receipt(curation_id))
    if receipt.project_uuid != service.scope.project_uuid:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/curations/{curation_id}/manual-matches/{article_parse_run_id}/{article_post_ordinal}",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def get_manual_match_resolution(
    request: Request,
    integrated_project_id: UUID,
    curation_id: str,
    article_parse_run_id: str,
    article_post_ordinal: int,
    manual_revision: int | None = Query(default=None, ge=0),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    archive = _project_curation(service, curation_id)
    result = run(
        lambda: archive.manual_match_resolution(
            curation_id,
            article_parse_run_id,
            article_post_ordinal,
            manual_revision=manual_revision,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/curations/{curation_id}/manual-matches/{article_parse_run_id}/{article_post_ordinal}/history",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def list_manual_match_history(
    request: Request,
    integrated_project_id: UUID,
    curation_id: str,
    article_parse_run_id: str,
    article_post_ordinal: int,
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    archive = _project_curation(service, curation_id)
    result = run(
        lambda: archive.manual_match_history(
            curation_id,
            article_parse_run_id,
            article_post_ordinal,
            limit=limit,
            offset=offset,
        )
    )
    return ArchiveResultResponse.model_validate(
        response(service, {"items": result, "limit": limit, "offset": offset})
    )


@router.post(
    "/curations/{curation_id}/snapshots",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def create_curation_snapshot(
    request: Request,
    integrated_project_id: UUID,
    curation_id: str,
    body: CurationSnapshotCreateRequest,
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    archive = _project_curation(service, curation_id)
    result = run(
        lambda: archive.create_snapshot(
            curation_id=curation_id,
            expected_revision=body.expected_revision,
            ordered_subject_keys=tuple(body.ordered_subject_keys),
        )
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/curations/{curation_id}/snapshots",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def list_curation_snapshots(
    request: Request,
    integrated_project_id: UUID,
    curation_id: str,
    limit: int = Query(default=50, ge=1, le=50),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    archive = run(lambda: service.curation())
    receipt = run(lambda: archive.store.get_receipt(curation_id))
    if receipt.project_uuid != service.scope.project_uuid:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    result = run(
        lambda: archive.store.list_snapshots(curation_id, limit=limit, offset=offset)
    )
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/curation-snapshots/{snapshot_id}",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def get_curation_snapshot(
    request: Request, integrated_project_id: UUID, snapshot_id: int
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    archive = run(lambda: service.curation())
    snapshot = run(lambda: archive.get_snapshot(snapshot_id))
    receipt = run(lambda: archive.store.get_receipt(snapshot.curation_id))
    if receipt.project_uuid != service.scope.project_uuid:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    return ArchiveResultResponse.model_validate(response(service, snapshot))


@router.post(
    "/episode-restores",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def create_episode_restore(
    request: Request,
    integrated_project_id: UUID,
    body: EpisodeRestoreCreateRequest,
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    episodes = tuple(
        EpisodeDefinition(
            episode.episode_key,
            episode.episode_order,
            episode.order_state,
            episode.title,
            episode.title_state,
            tuple(episode.subject_keys),
            tuple(
                EpisodeArticleSelection(
                    CurationEvidenceRef(item.parse_run_id, item.post_ordinal),
                    item.order_state,
                    item.order_evidence,
                )
                for item in episode.article_refs
            ),
        )
        for episode in body.episodes
    )
    items = tuple(
        EpisodeItemSelection(
            item.subject_key,
            CurationEvidenceRef(item.parse_run_id, item.post_ordinal),
            item.role,
            item.section,
            item.body_inclusion,
            item.reason,
        )
        for item in body.items
    )
    plan = EpisodeRestorePlan(
        service.scope.project_uuid,
        body.curation_id,
        body.snapshot_id,
        body.manual_match_revision,
        episodes,
        items,
    )
    result = run(lambda: service.restore().restore(plan))
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/episode-restores/{restore_id}",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
)
def get_episode_restore_revision(
    request: Request,
    integrated_project_id: UUID,
    restore_id: str,
    revision: int = Query(ge=1),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    record = run(lambda: service.restore().get_revision(restore_id, revision))
    if record.project_uuid != service.scope.project_uuid:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    result = {
        "restore_id": record.restore_id,
        "revision": record.revision,
        "input_fingerprint": record.input_fingerprint,
        "workspace_id": record.workspace_id,
        "project_uuid": record.project_uuid,
        "curation_id": record.curation_id,
        "snapshot_id": record.snapshot_id,
        "snapshot_fingerprint": record.snapshot_fingerprint,
        "curation_revision": record.curation_revision,
        "manual_match_revision": record.manual_match_revision,
        "created_at": record.created_at,
    }
    return ArchiveResultResponse.model_validate(response(service, result))


@router.get(
    "/episode-restores/{restore_id}/episodes/{episode_id}/page",
    response_model=ArchiveResultResponse,
    responses=ERROR_RESPONSES,
    description="NovelExport v1 page stays within its CORE item and UTF-8 byte bounds.",
)
def get_episode_export_page(
    request: Request,
    integrated_project_id: UUID,
    restore_id: str,
    episode_id: int,
    revision: int = Query(ge=1),
    item_offset: int = Query(default=0, ge=0),
    body_offset: int = Query(default=0, ge=0),
    item_limit: int = Query(default=50, ge=1, le=50),
    byte_budget: int = Query(default=48_000, ge=1024, le=61_440),
) -> ArchiveResultResponse:
    service = run(lambda: application_service(request, integrated_project_id))
    archive = run(lambda: service.restore())
    record = run(lambda: archive.get_revision(restore_id, revision))
    if record.project_uuid != service.scope.project_uuid:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    page = run(
        lambda: archive.episode_page(
            restore_id,
            revision,
            episode_id,
            item_offset=item_offset,
            body_offset=body_offset,
            item_limit=item_limit,
            byte_budget=byte_budget,
        )
    )
    return ArchiveResultResponse.model_validate(response(service, page))
