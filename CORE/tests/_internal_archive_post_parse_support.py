"""Local capture helpers for the internal Archive parser tests."""

from pathlib import Path

from novel_core.internal_archive_post_parse_store import InternalArchivePostParseStore
from novel_core.internal_archive_post_parser import InternalArchivePostParser
from novel_core.internal_archive_source_store import (
    InternalArchiveSourceStore,
    StoredSource,
)


def create_capture(
    source_store: InternalArchiveSourceStore,
    *,
    url: str,
    seed_kind: str,
    content: bytes,
    content_type: str | None = "text/html; charset=utf-8",
) -> StoredSource:
    return source_store.store_source_bytes(
        url,
        content,
        seed_kind=seed_kind,
        source_kind="http",
        requested_url=url,
        final_url=url,
        http_status=200,
        content_type=content_type,
    )


def create_parser(
    workspace_root: Path,
) -> tuple[
    InternalArchiveSourceStore,
    InternalArchivePostParseStore,
    InternalArchivePostParser,
]:
    source_store = InternalArchiveSourceStore.initialize(workspace_root)
    parse_store = InternalArchivePostParseStore.initialize(workspace_root)
    return (
        source_store,
        parse_store,
        InternalArchivePostParser(source_store, parse_store),
    )
