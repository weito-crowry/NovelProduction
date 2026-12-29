"""Typed contracts for scoped curation decisions and immutable snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

CurationDecision = Literal["adopt", "exclude", "hold", "undecided"]
CurationProposal = Literal["adopt", "exclude", "hold", "undecided"]
ManualMatchDecisionValue = Literal["adopt", "reject", "hold"]
ManualMatchState = Literal["linked", "held", "unmatched"]
CurationClassificationStatus = Literal["succeeded", "partial"]
CurationArticleCoverage = Literal["complete", "partial", "unknown"]
SEMANTIC_CURATION_SCHEMA_VERSION = 1
MAX_CURATION_PAGE_SIZE = 100
MAX_CURATION_DECISIONS_PER_BATCH = 200
MAX_CURATION_REASON_CHARS = 2000
MAX_CURATION_ACTOR_CHARS = 120
MAX_CURATION_EVIDENCE_REFS = 50


class InternalArchiveCurationError(RuntimeError):
    """Base error for internal Archive curation persistence."""


class CurationInputValidationError(InternalArchiveCurationError):
    """An upstream reference, decision, or snapshot input is invalid."""


class CurationStoreNotInitializedError(InternalArchiveCurationError):
    """The dedicated curation database has not been explicitly initialized."""


class CurationStoreOwnershipError(InternalArchiveCurationError):
    """The curation database belongs to another internal workspace."""


class CurationStoreSchemaError(InternalArchiveCurationError):
    """The curation database schema is unsupported or inconsistent."""


class CurationRecordNotFoundError(InternalArchiveCurationError):
    """A curation run or immutable snapshot does not exist."""


class CurationRevisionConflictError(InternalArchiveCurationError):
    """The expected curation revision is stale."""


@dataclass(frozen=True, slots=True)
class SemanticResultSelection:
    task_id: int
    result_id: int
    revision: int


@dataclass(frozen=True, slots=True)
class CurationEvidenceRef:
    parse_run_id: str
    post_ordinal: int


@dataclass(frozen=True, slots=True)
class CurationDecisionOperation:
    subject_key: str
    decision: CurationDecision
    reason: str
    evidence_refs: tuple[CurationEvidenceRef, ...] = ()


@dataclass(frozen=True, slots=True)
class ManualMatchDecisionOperation:
    article_parse_run_id: str
    article_post_ordinal: int
    candidate_ordinal: int
    subject_key: str
    decision: ManualMatchDecisionValue
    reason: str
    evidence_refs: tuple[CurationEvidenceRef, ...]


@dataclass(frozen=True, slots=True)
class CurationCandidateSeed:
    subject_key: str
    actor_status: str
    actor_reason: str
    listing_status: str
    listing_reason: str
    proposal: CurationProposal
    proposal_reason: str
    semantic_work_belonging: str | None
    semantic_post_kind: str | None
    semantic_task_id: int | None
    semantic_result_id: int | None
    semantic_result_revision: int | None
    semantic_result_fingerprint: str | None
    semantic_work_reason: str | None
    semantic_kind_reason: str | None
    semantic_hold_reason: str | None
    semantic_evidence_refs: tuple[CurationEvidenceRef, ...]
    observations: tuple[CurationEvidenceRef, ...]


@dataclass(frozen=True, slots=True)
class CurationMatchCandidateSeed:
    article_parse_run_id: str
    article_post_ordinal: int
    candidate_ordinal: int
    subject_key: str
    mechanical_status: str


@dataclass(frozen=True, slots=True)
class CurationListingSeed:
    article_parse_run_id: str
    article_post_ordinal: int
    resolution: str
    reason: str
    subject_key: str | None
    candidates: tuple[CurationMatchCandidateSeed, ...]


@dataclass(frozen=True, slots=True)
class CurationRunReceipt:
    curation_id: str
    workspace_id: str
    project_uuid: str
    classification_run_id: str
    classification_status: CurationClassificationStatus
    article_coverage: CurationArticleCoverage
    input_fingerprint: str
    candidate_count: int
    listing_count: int
    current_revision: int
    manual_revision: int
    reused: bool


@dataclass(frozen=True, slots=True)
class CurationCandidate:
    curation_id: str
    subject_key: str
    actor_status: str
    actor_reason: str
    listing_status: str
    listing_reason: str
    proposal: CurationProposal
    proposal_reason: str
    semantic_work_belonging: str | None
    semantic_post_kind: str | None
    semantic_task_id: int | None
    semantic_result_id: int | None
    semantic_result_revision: int | None
    semantic_result_fingerprint: str | None
    semantic_work_reason: str | None
    semantic_kind_reason: str | None
    semantic_hold_reason: str | None
    semantic_evidence_refs: tuple[CurationEvidenceRef, ...]
    observations: tuple[CurationEvidenceRef, ...]
    decision: CurationDecision
    decision_revision: int | None
    decision_reason: str | None
    decision_evidence_refs: tuple[CurationEvidenceRef, ...]
    decision_actor: str | None


@dataclass(frozen=True, slots=True)
class CurationDecisionReceipt:
    curation_id: str
    revision: int
    request_fingerprint: str
    operation_count: int
    reused: bool


@dataclass(frozen=True, slots=True)
class CurationCounts:
    adopt: int
    exclude: int
    hold: int
    undecided: int


@dataclass(frozen=True, slots=True)
class CurationPage:
    total: int
    items: tuple[CurationCandidate, ...]
    counts: CurationCounts
    current_revision: int


@dataclass(frozen=True, slots=True)
class ManualMatchDecisionRecord:
    curation_id: str
    article_parse_run_id: str
    article_post_ordinal: int
    candidate_ordinal: int
    subject_key: str
    decision: ManualMatchDecisionValue
    revision: int
    batch_revision: int
    reason: str
    evidence_refs: tuple[CurationEvidenceRef, ...]
    actor_label: str
    created_at: str


@dataclass(frozen=True, slots=True)
class ManualMatchResolution:
    curation_id: str
    article_parse_run_id: str
    article_post_ordinal: int
    state: ManualMatchState
    subject_key: str | None
    reason: str
    candidate_count: int
    matched_remaining_count: int


@dataclass(frozen=True, slots=True)
class ManualMatchReceipt:
    curation_id: str
    revision: int
    request_fingerprint: str
    operation_count: int
    reused: bool


@dataclass(frozen=True, slots=True)
class CurationSnapshotItem:
    ordinal: int
    subject_key: str
    decision_revision: int
    decision_reason: str
    decision_evidence_refs: tuple[CurationEvidenceRef, ...]
    observations: tuple[CurationEvidenceRef, ...]
    semantic_task_id: int | None
    semantic_result_id: int | None
    semantic_result_revision: int | None
    semantic_result_fingerprint: str | None


@dataclass(frozen=True, slots=True)
class CurationSnapshot:
    snapshot_id: int
    curation_id: str
    classification_run_id: str
    classification_status: CurationClassificationStatus
    article_coverage: CurationArticleCoverage
    curation_revision: int
    fingerprint: str
    complete: bool
    counts: CurationCounts
    items: tuple[CurationSnapshotItem, ...]
    created_at: str
    reused: bool
