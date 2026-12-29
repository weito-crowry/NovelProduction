"""Immutable models for source snapshots adopted by Novel drafts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from novel_core._internal_archive_episode_restore_models import (
    EpisodeRestoreRevisionRecord,
)


class InternalArchiveSourceSnapshotError(RuntimeError):
    """Base error for source snapshot capture and adoption."""


class SourceSnapshotScopeError(InternalArchiveSourceSnapshotError):
    """Raised when Registry, Archive, and Novel references do not match."""


class SourceSnapshotValidationError(InternalArchiveSourceSnapshotError):
    """Raised when an Archive restore revision is not a valid source."""


class SourceSnapshotNotFoundError(InternalArchiveSourceSnapshotError):
    """Raised when a snapshot is absent from the selected Novel database."""


class EpisodeRestoreReader(Protocol):
    """Read one pinned Phase 3-D restore revision without mutating Archive."""

    @property
    def workspace_id(self) -> str: ...

    def get_revision(
        self, restore_id: str, revision: int
    ) -> EpisodeRestoreRevisionRecord: ...


@dataclass(frozen=True, slots=True)
class SourceSnapshot:
    snapshot_id: str
    integrated_project_id: str
    novel_slug: str
    workspace_id: str
    archive_project_uuid: str
    restore_id: str
    restore_revision: int
    curation_id: str
    curation_snapshot_id: int
    curation_revision: int
    curation_snapshot_fingerprint: str
    manual_match_revision: int
    episode_id: int
    fingerprint: str
    source_hash: str
    effective_hash: str
    completeness: dict[str, object]
    locators: dict[str, object]
    content: dict[str, object]
    created_at: str


@dataclass(frozen=True, slots=True)
class SourceAdoption:
    adoption_id: str
    integrated_project_id: str
    snapshot_id: str
    episode_id: int
    expected_draft_id: int
    expected_revision: int
    draft_id: int
    draft_revision: int
    reason: str
    text_changed: bool
    created_at: str
