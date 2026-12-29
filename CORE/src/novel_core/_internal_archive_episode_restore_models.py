"""Typed inputs and immutable records for episode restoration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from novel_core._internal_archive_curation_models import CurationEvidenceRef

EpisodeOrderState = Literal["confirmed", "provisional", "unknown"]
EpisodeTitleState = Literal["specified", "undecided"]
EpisodeRole = Literal[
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
EpisodeSection = Literal["main", "supplement", "none"]
EpisodeBodyInclusion = Literal["included", "excluded", "undecided"]


class InternalArchiveEpisodeRestoreError(RuntimeError):
    """Base error for immutable episode restoration."""


class EpisodeRestoreInputError(InternalArchiveEpisodeRestoreError):
    """An explicit restore choice or upstream reference is invalid."""


class EpisodeRestoreStoreNotInitializedError(InternalArchiveEpisodeRestoreError):
    """The dedicated episode restore store was not initialized."""


class EpisodeRestoreStoreOwnershipError(InternalArchiveEpisodeRestoreError):
    """The episode restore store belongs to another workspace."""


class EpisodeRestoreStoreSchemaError(InternalArchiveEpisodeRestoreError):
    """The episode restore store has an unknown or incomplete schema."""


@dataclass(frozen=True, slots=True)
class EpisodeArticleSelection:
    """One explicitly ordered listing observation used as episode provenance."""

    ref: CurationEvidenceRef
    order_state: EpisodeOrderState
    order_evidence: str


@dataclass(frozen=True, slots=True)
class EpisodeItemSelection:
    """Explicit C1 observation and projection choices for one adopted subject."""

    subject_key: str
    observation: CurationEvidenceRef
    role: EpisodeRole
    section: EpisodeSection
    body_inclusion: EpisodeBodyInclusion
    reason: str


@dataclass(frozen=True, slots=True)
class EpisodeDefinition:
    """Explicit episode boundary, title, order, and adopted subject membership."""

    episode_key: str
    episode_order: int | None
    order_state: EpisodeOrderState
    title: str | None
    title_state: EpisodeTitleState
    subject_keys: tuple[str, ...]
    article_refs: tuple[EpisodeArticleSelection, ...] = ()


@dataclass(frozen=True, slots=True)
class EpisodeRestorePlan:
    """A complete, explicit projection of one immutable C3 snapshot."""

    project_uuid: str
    curation_id: str
    snapshot_id: int
    manual_match_revision: int
    episodes: tuple[EpisodeDefinition, ...]
    items: tuple[EpisodeItemSelection, ...]


@dataclass(frozen=True, slots=True)
class EpisodeRestoreReceipt:
    restore_id: str
    revision: int
    input_fingerprint: str
    workspace_id: str
    project_uuid: str
    curation_id: str
    snapshot_id: int
    curation_revision: int
    manual_match_revision: int
    reused: bool


@dataclass(frozen=True, slots=True)
class EpisodeRestoreRevisionRecord:
    restore_id: str
    revision: int
    input_fingerprint: str
    workspace_id: str
    project_uuid: str
    curation_id: str
    snapshot_id: int
    snapshot_fingerprint: str
    curation_revision: int
    manual_match_revision: int
    configuration_json: str
    documents_json: str
    created_at: str
