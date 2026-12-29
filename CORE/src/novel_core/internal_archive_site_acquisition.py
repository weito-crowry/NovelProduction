"""Finite site-aware acquisition through the B3 HTTP capture service."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

import httpx

from novel_core.internal_archive_http_acquisition import (
    HTTPAcquisitionError,
    acquire_http_url,
)
from novel_core.internal_archive_site_adapters import (
    SeedKind,
    SiteAdapterError,
    SiteURL,
    identify_site_url,
    resolve_site_targets,
)
from novel_core.internal_archive_source_store import (
    InternalArchiveSourceStore,
    InternalArchiveStoreError,
    StoredSource,
)

_DEFAULT_MAX_TARGETS = 100
_MAX_TARGETS = 500
_MAX_SEEDS = 50
TransportFactory = Callable[[], httpx.BaseTransport]
AddressResolver = Callable[[str, int], Sequence[str]]


@dataclass(frozen=True, slots=True)
class SiteAcquisitionItem:
    url: str
    seed_kind: SeedKind | None
    depth: int
    stored: StoredSource | None
    acquisition_error_kind: str | None = None
    acquisition_error_message: str | None = None
    resolution_error_kind: str | None = None
    resolution_error_message: str | None = None


@dataclass(frozen=True, slots=True)
class SiteAcquisitionResult:
    status: Literal["succeeded", "partial", "failed"]
    items: tuple[SiteAcquisitionItem, ...]
    target_count: int
    duplicate_count: int
    truncated: bool


def acquire_site_sources(
    seed_urls: Sequence[str],
    store: InternalArchiveSourceStore,
    *,
    max_targets: int = _DEFAULT_MAX_TARGETS,
    owner_project_uuid: str | None = None,
    transport_factory: TransportFactory | None = None,
    address_resolver: AddressResolver | None = None,
) -> SiteAcquisitionResult:
    """Acquire explicit supported seeds and at most two supported link steps.

    Site URL discovery is limited to aggregator_index -> aggregator_article ->
    thread and board_index -> thread. Each HTTP request is delegated to the B3
    ``acquire_http_url`` implementation; a failed item does not discard captures
    already written for earlier items.
    """
    if isinstance(seed_urls, (str, bytes)) or not isinstance(seed_urls, Sequence):
        raise ValueError("seed_urls must be an explicit sequence of URLs")
    if not seed_urls or len(seed_urls) > _MAX_SEEDS:
        raise ValueError(f"seed_urls must contain between 1 and {_MAX_SEEDS} URLs")
    if (
        not isinstance(max_targets, int)
        or isinstance(max_targets, bool)
        or not 0 <= max_targets <= _MAX_TARGETS
    ):
        raise ValueError(f"max_targets must be between 0 and {_MAX_TARGETS}")

    items: list[SiteAcquisitionItem] = []
    pending: list[tuple[SiteURL | None, int, SiteAcquisitionItem | None]] = []
    seen: set[str] = set()
    duplicate_count = 0
    for value in seed_urls:
        if not isinstance(value, str):
            pending.append(
                (
                    None,
                    0,
                    SiteAcquisitionItem(
                        repr(value), None, 0, None, "invalid_url", "URL must be text"
                    ),
                )
            )
            continue
        site_url = identify_site_url(value)
        if site_url is None:
            error_kind = "invalid_or_unsupported_url"
            pending.append(
                (
                    None,
                    0,
                    SiteAcquisitionItem(
                        value,
                        None,
                        0,
                        None,
                        error_kind,
                        "URL is invalid or is not a supported site seed",
                    ),
                )
            )
            continue
        if site_url.canonical_url in seen:
            duplicate_count += 1
            continue
        seen.add(site_url.canonical_url)
        pending.append((site_url, 0, None))

    target_count = 0
    truncated = False
    while pending:
        next_layer: list[tuple[SiteURL | None, int, SiteAcquisitionItem | None]] = []
        for site_url, depth, initial_failure in pending:
            if site_url is None:
                if initial_failure is not None:
                    items.append(initial_failure)
                continue
            try:
                stored = acquire_http_url(
                    site_url.canonical_url,
                    store,
                    seed_kind=site_url.seed_kind,
                    owner_project_uuid=owner_project_uuid,
                    transport=(
                        None if transport_factory is None else transport_factory()
                    ),
                    address_resolver=address_resolver,
                )
            except HTTPAcquisitionError as error:
                items.append(
                    SiteAcquisitionItem(
                        site_url.canonical_url,
                        site_url.seed_kind,
                        depth,
                        None,
                        error.error_kind,
                        str(error),
                    )
                )
                continue
            except (InternalArchiveStoreError, OSError, ValueError) as error:
                items.append(
                    SiteAcquisitionItem(
                        site_url.canonical_url,
                        site_url.seed_kind,
                        depth,
                        None,
                        "store_error",
                        str(error),
                    )
                )
                continue

            item = SiteAcquisitionItem(
                site_url.canonical_url, site_url.seed_kind, depth, stored
            )
            items.append(item)
            remaining = max_targets - target_count
            try:
                raw_html = store.read_raw(stored.capture.artifact.sha256)
                resolution = resolve_site_targets(
                    stored.capture.requested_url or site_url.canonical_url,
                    raw_html,
                    base_url=stored.capture.final_url or site_url.canonical_url,
                    content_type=stored.capture.content_type,
                    max_targets=remaining,
                )
            except SiteAdapterError as error:
                items[-1] = SiteAcquisitionItem(
                    item.url,
                    item.seed_kind,
                    item.depth,
                    stored,
                    resolution_error_kind=error.error_kind,
                    resolution_error_message=str(error),
                )
                continue
            except InternalArchiveStoreError as error:
                items[-1] = SiteAcquisitionItem(
                    item.url,
                    item.seed_kind,
                    item.depth,
                    stored,
                    resolution_error_kind="raw_artifact_error",
                    resolution_error_message=str(error),
                )
                continue

            duplicate_count += resolution.duplicate_count
            truncated = truncated or resolution.truncated
            for target in resolution.targets:
                if target.canonical_url in seen:
                    duplicate_count += 1
                    continue
                seen.add(target.canonical_url)
                target_count += 1
                next_layer.append((target, depth + 1, None))
        pending = next_layer

    has_failure = truncated or any(
        item.acquisition_error_kind is not None
        or item.resolution_error_kind is not None
        for item in items
    )
    has_capture = any(item.stored is not None for item in items)
    status: Literal["succeeded", "partial", "failed"]
    if not has_capture:
        status = "failed"
    elif has_failure:
        status = "partial"
    else:
        status = "succeeded"
    return SiteAcquisitionResult(
        status, tuple(items), target_count, duplicate_count, truncated
    )
