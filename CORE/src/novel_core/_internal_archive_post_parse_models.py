"""Typed contracts and errors for internal Archive post parsing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from novel_core.internal_archive_parsing.models import (
    Diagnostic,
    PageKind,
    ParsePage,
    ParseStatus,
    PostObservation,
)

ParseResultStatus = Literal["succeeded", "partial", "empty"]


class InternalArchivePostParseError(RuntimeError):
    """Base error for internal Archive post parsing and persistence."""


class PostParseStoreNotInitializedError(InternalArchivePostParseError):
    """The parse-only database has not been explicitly initialized."""


class PostParseStoreOwnershipError(InternalArchivePostParseError):
    """The parse database does not belong to the selected internal workspace."""


class PostParseStoreSchemaError(InternalArchivePostParseError):
    """The parse-only database has an unknown or incomplete schema."""


class PostCaptureNotFoundError(InternalArchivePostParseError):
    """The requested capture ID is not present in the B1 source store."""


class UnsupportedPostFormatError(InternalArchivePostParseError):
    """The capture URL or seed kind has no supported post parser."""


class PostParseFailedError(InternalArchivePostParseError):
    """The selected site parser rejected the captured page as incomplete."""

    def __init__(self, message: str, diagnostics: tuple[Diagnostic, ...] = ()) -> None:
        super().__init__(message)
        self.diagnostics = diagnostics


@dataclass(frozen=True, slots=True)
class PostParseRunRecord:
    run_id: str
    workspace_id: str
    capture_id: int
    raw_sha256: str
    seed_kind: str
    source_url: str
    requested_url: str | None
    final_url: str | None
    parser_id: str
    parser_version: str
    settings_json: str
    page_kind: PageKind
    title: str | None
    encoding: str
    encoding_source: str
    parser_status: ParseStatus
    status: ParseResultStatus
    record_count: int
    created_at: str


@dataclass(frozen=True, slots=True)
class PostParseRunResult:
    record: PostParseRunRecord
    page: ParsePage
    reused: bool


@dataclass(frozen=True, slots=True)
class PostParseObservationPage:
    observation: PostObservation
    body_offset: int
    next_body_offset: int | None


@dataclass(frozen=True, slots=True)
class PostParseRunPage:
    record: PostParseRunRecord
    total_posts: int
    offset: int
    next_offset: int | None
    posts: tuple[PostParseObservationPage, ...]
