"""Typed contracts for deterministic internal Archive matching and classification."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ActorStatus = Literal["target_author", "other_author", "unknown"]
ListingStatus = Literal["listed", "not_listed", "unknown"]
ArticleCoverage = Literal["complete", "partial", "unknown"]
MatchStatus = Literal["matched", "ambiguous", "unmatched", "conflict"]
MatchRunStatus = Literal["succeeded", "partial"]
ClassificationRunStatus = Literal["succeeded", "partial"]
Resolution = Literal["linked", "held"]


class InternalArchiveClassificationError(RuntimeError):
    """Base error for deterministic matching and classification."""


class ClassificationStoreNotInitializedError(InternalArchiveClassificationError):
    """The dedicated classification database has not been initialized."""


class ClassificationStoreOwnershipError(InternalArchiveClassificationError):
    """The classification database belongs to another internal workspace."""


class ClassificationStoreSchemaError(InternalArchiveClassificationError):
    """The classification database schema is unknown or incomplete."""


class ClassificationInputValidationError(InternalArchiveClassificationError):
    """A selected parse, project, identity, or matching run is invalid."""


@dataclass(frozen=True, slots=True)
class CapAlias:
    provider: str
    board_key: str
    exact_name: str
    evidence: str


@dataclass(frozen=True, slots=True)
class AuthorIdentityRecord:
    identity_id: str
    project_uuid: str
    label: str
    configured_by: Literal["user", "agent"]
    evidence: str
    trip_aliases: tuple[str, ...]
    cap_aliases: tuple[CapAlias, ...]
    config_fingerprint: str
    created_at: str


@dataclass(frozen=True, slots=True)
class CandidateObservation:
    parse_run_id: str
    post_ordinal: int
    evidence: dict[str, object]


@dataclass(frozen=True, slots=True)
class MatchCandidateSnapshot:
    candidate_ordinal: int
    subject_key: str
    thread_parse_run_id: str
    thread_post_ordinal: int
    mechanical_status: MatchStatus
    evidence: dict[str, object]
    observations: tuple[CandidateObservation, ...]


@dataclass(frozen=True, slots=True)
class MatchItemSnapshot:
    article_parse_run_id: str
    article_post_ordinal: int
    mechanical_status: MatchStatus
    reason: str
    evidence: dict[str, object]
    candidates: tuple[MatchCandidateSnapshot, ...]


@dataclass(frozen=True, slots=True)
class MatchPlan:
    status: MatchRunStatus
    summary: dict[str, object]
    items: tuple[MatchItemSnapshot, ...]


@dataclass(frozen=True, slots=True)
class MatchRunRecord:
    run_id: str
    workspace_id: str
    project_uuid: str
    input_fingerprint: str
    rules_version: str
    status: MatchRunStatus
    summary: dict[str, object]
    thread_parse_run_ids: tuple[str, ...]
    article_parse_run_ids: tuple[str, ...]
    items: tuple[MatchItemSnapshot, ...]
    created_at: str
    reused: bool


@dataclass(frozen=True, slots=True)
class ClassificationObservationRef:
    parse_run_id: str
    post_ordinal: int
    role: Literal["selected", "alternate", "conflicting"]
    reason: str


@dataclass(frozen=True, slots=True)
class ClassificationPostSnapshot:
    subject_key: str
    thread_identity: tuple[str, str, str] | None
    original_number: int | None
    selected_parse_run_id: str
    selected_post_ordinal: int
    actor_status: ActorStatus
    actor_reason: str
    listing_status: ListingStatus
    listing_reason: str
    work_belonging: Literal["unknown"]
    post_kind: Literal["unknown"]
    acceptance: Literal["pending"]
    hold_reason: str | None
    observations: tuple[ClassificationObservationRef, ...]


@dataclass(frozen=True, slots=True)
class ListingCandidateRef:
    candidate_ordinal: int
    subject_key: str
    mechanical_status: MatchStatus


@dataclass(frozen=True, slots=True)
class ListingOccurrenceSnapshot:
    article_parse_run_id: str
    article_post_ordinal: int
    resolution: Resolution
    reason: str
    subject_key: str | None
    selected_candidate_ordinal: int | None
    candidates: tuple[ListingCandidateRef, ...]


@dataclass(frozen=True, slots=True)
class ClassificationPlan:
    status: ClassificationRunStatus
    summary: dict[str, object]
    posts: tuple[ClassificationPostSnapshot, ...]
    listings: tuple[ListingOccurrenceSnapshot, ...]


@dataclass(frozen=True, slots=True)
class ClassificationRunRecord:
    run_id: str
    workspace_id: str
    project_uuid: str
    matching_run_id: str
    author_identity_id: str
    input_fingerprint: str
    rules_version: str
    article_coverage: ArticleCoverage
    status: ClassificationRunStatus
    summary: dict[str, object]
    posts: tuple[ClassificationPostSnapshot, ...]
    listings: tuple[ListingOccurrenceSnapshot, ...]
    created_at: str
    reused: bool
