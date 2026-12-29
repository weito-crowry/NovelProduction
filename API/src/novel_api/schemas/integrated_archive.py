"""Strict request and bounded response envelopes for integrated Archive APIs."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ArchiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ArchiveResultResponse(BaseModel):
    integrated_project_id: UUID
    workspace_id: UUID
    project_uuid: UUID
    result: Any


class ArchiveInitializationResponse(BaseModel):
    integrated_project_id: UUID
    workspace_id: UUID
    project_uuid: UUID
    initialized_stores: tuple[str, ...]


class HttpAcquireRequest(ArchiveRequest):
    url: str = Field(min_length=1, max_length=4096)


class LocalAcquireRequest(ArchiveRequest):
    source_root_index: int = Field(ge=0, le=31)
    relative_path: str = Field(min_length=1, max_length=4096)


class SiteDiscoveryRequest(ArchiveRequest):
    seed_urls: list[str] = Field(min_length=1, max_length=50)
    max_targets: int = Field(default=100, ge=0, le=500)


class ParseCaptureRequest(ArchiveRequest):
    encoding_override: str | None = Field(default=None, max_length=80)


class AuthorCapAliasRequest(ArchiveRequest):
    provider: Literal["shitaraba"]
    board_key: str = Field(min_length=1, max_length=512)
    exact_name: str = Field(min_length=2, max_length=256)
    evidence: str = Field(min_length=1, max_length=2000)


class AuthorIdentityCreateRequest(ArchiveRequest):
    label: str = Field(min_length=1, max_length=200)
    configured_by: Literal["user", "agent"]
    evidence: str = Field(min_length=1, max_length=2000)
    trip_aliases: list[str] = Field(max_length=20)
    cap_aliases: list[AuthorCapAliasRequest] = Field(max_length=20)


class MatchingRunCreateRequest(ArchiveRequest):
    thread_parse_run_ids: list[str] = Field(min_length=1, max_length=50)
    article_parse_run_ids: list[str] = Field(min_length=1, max_length=200)


class ClassificationRunCreateRequest(ArchiveRequest):
    author_identity_id: str = Field(min_length=1, max_length=128)
    matching_run_id: str = Field(min_length=1, max_length=64)
    article_coverage: Literal["complete", "partial", "unknown"]


class SemanticTaskCreateRequest(ArchiveRequest):
    classification_run_id: str = Field(min_length=1, max_length=64)
    subject_keys: list[str] = Field(min_length=1, max_length=20)
    context_window: int = Field(default=2, ge=0, le=5)
    agent_profile: str = Field(
        default="external-agent-v1", min_length=1, max_length=120
    )


class SemanticEvidenceRequest(ArchiveRequest):
    parse_run_id: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    post_ordinal: int = Field(ge=1)


class SemanticResultRequest(ArchiveRequest):
    task_id: int = Field(ge=1)
    task_fingerprint: str = Field(
        min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"
    )
    work_belonging: Literal["target", "other_work", "unrelated", "unknown"]
    work_reason: str = Field(min_length=1, max_length=1000)
    post_kind: Literal[
        "main",
        "title",
        "bonus",
        "correction",
        "setting",
        "notice",
        "chat",
        "reader",
        "unknown",
    ]
    kind_reason: str = Field(min_length=1, max_length=1000)
    evidence_refs: list[SemanticEvidenceRequest] = Field(min_length=1, max_length=20)
    actor_label: str = Field(min_length=1, max_length=120)
    agent_profile: str = Field(min_length=1, max_length=120)
    confidence: Literal["high", "medium", "low"] | None = None
    hold_reason: str | None = Field(default=None, max_length=1000)
    provider: str | None = Field(default=None, max_length=120)
    model: str | None = Field(default=None, max_length=120)


class SemanticResultsSubmitRequest(ArchiveRequest):
    classification_run_id: str = Field(min_length=1, max_length=64)
    results: list[SemanticResultRequest] = Field(min_length=1, max_length=20)


class SemanticTasksListRequest(ArchiveRequest):
    classification_run_id: str = Field(min_length=1, max_length=64)


class CurationSemanticSelectionRequest(ArchiveRequest):
    task_id: int = Field(ge=1)
    result_id: int = Field(ge=1)
    revision: int = Field(ge=1)


class CurationCreateRequest(ArchiveRequest):
    classification_run_id: str = Field(min_length=1, max_length=64)
    semantic_results: list[CurationSemanticSelectionRequest] = Field(max_length=200)


class CurationEvidenceRequest(ArchiveRequest):
    parse_run_id: str = Field(min_length=1, max_length=64)
    post_ordinal: int = Field(ge=1)


class CurationDecisionRequest(ArchiveRequest):
    subject_key: str = Field(min_length=1, max_length=256)
    decision: Literal["adopt", "exclude", "hold", "undecided"]
    reason: str = Field(min_length=1, max_length=2000)
    evidence_refs: list[CurationEvidenceRequest] = Field(max_length=50)


class CurationDecisionsApplyRequest(ArchiveRequest):
    expected_revision: int = Field(ge=0)
    actor_label: str = Field(min_length=1, max_length=120)
    operations: list[CurationDecisionRequest] = Field(min_length=1, max_length=200)


class ManualMatchDecisionRequest(ArchiveRequest):
    article_parse_run_id: str = Field(min_length=1, max_length=64)
    article_post_ordinal: int = Field(ge=1)
    candidate_ordinal: int = Field(ge=1)
    subject_key: str = Field(min_length=1, max_length=256)
    decision: Literal["adopt", "reject", "hold"]
    reason: str = Field(min_length=1, max_length=2000)
    evidence_refs: list[CurationEvidenceRequest] = Field(min_length=1, max_length=50)


class ManualMatchDecisionsApplyRequest(ArchiveRequest):
    expected_revision: int = Field(ge=0)
    actor_label: Literal["agent", "human"]
    operations: list[ManualMatchDecisionRequest] = Field(min_length=1, max_length=200)


class CurationSnapshotCreateRequest(ArchiveRequest):
    expected_revision: int = Field(ge=0)
    ordered_subject_keys: list[str] = Field(max_length=10000)


class EpisodeArticleSelectionRequest(ArchiveRequest):
    parse_run_id: str = Field(min_length=1, max_length=64)
    post_ordinal: int = Field(ge=1)
    order_state: Literal["confirmed", "provisional", "unknown"]
    order_evidence: str = Field(max_length=2000)


class EpisodeItemSelectionRequest(ArchiveRequest):
    subject_key: str = Field(min_length=1, max_length=256)
    parse_run_id: str = Field(min_length=1, max_length=64)
    post_ordinal: int = Field(ge=1)
    role: Literal[
        "candidate",
        "main",
        "title",
        "bonus",
        "reference",
        "correction",
        "setting",
        "notice",
        "chat",
        "reader",
        "duplicate",
        "other",
        "unassigned",
    ]
    section: Literal["main", "supplement", "none"]
    body_inclusion: Literal["included", "excluded", "undecided"]
    reason: str = Field(max_length=2000)


class EpisodeDefinitionRequest(ArchiveRequest):
    episode_key: str = Field(min_length=1, max_length=256)
    episode_order: int | None = Field(default=None, ge=1)
    order_state: Literal["confirmed", "provisional", "unknown"]
    title: str | None = Field(default=None, max_length=1000)
    title_state: Literal["specified", "undecided"]
    subject_keys: list[str] = Field(min_length=1, max_length=10000)
    article_refs: list[EpisodeArticleSelectionRequest] = Field(max_length=10000)


class EpisodeRestoreCreateRequest(ArchiveRequest):
    curation_id: str = Field(min_length=1, max_length=64)
    snapshot_id: int = Field(ge=1)
    manual_match_revision: int = Field(ge=0)
    episodes: list[EpisodeDefinitionRequest] = Field(min_length=1, max_length=10000)
    items: list[EpisodeItemSelectionRequest] = Field(min_length=1, max_length=10000)


class SourceSnapshotCaptureRequest(ArchiveRequest):
    restore_id: str = Field(min_length=1, max_length=64)
    restore_revision: int = Field(ge=1)
    episode_id: int = Field(ge=1)


class SourceSnapshotAdoptRequest(ArchiveRequest):
    episode_id: int = Field(ge=1)
    expected_draft_id: int = Field(ge=1)
    expected_revision: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=1000)
    html: str | None = None
    metadata_updates: dict[str, Any] | None = None
    source_agent: str | None = Field(default=None, max_length=200)


class PageRequest(ArchiveRequest):
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=1000000)
